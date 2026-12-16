"""Edge-scan evaluation engine (pure, deterministic, columnar)."""
from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date
from typing import Any

import numpy as np

from backend_nautilus.analysis.edge_scan.columns import (
    build_conditions_from_columns,
    columnar_from_bars,
    condition_mask,
    window_indices,
)
from backend_nautilus.analysis.edge_scan.conditions import (
    condition_sort_key,
)
from backend_nautilus.analysis.edge_scan.models import (
    Bar,
    ColumnarBars,
    Condition,
    RegimeAssignment,
    RegimeBarCount,
    RegimeBaselineRow,
    ScanConfig,
    ScanResult,
    ScanRow,
    SurvivorEvidence,
    WindowStats,
)
from backend_nautilus.analysis.edge_scan.regimes import (
    build_key_regime_assignment,
    build_trend_regime_assignment,
    build_session_regime_assignment,
)
from backend_nautilus.analysis.edge_scan.stats import (
    benjamini_hochberg,
    bh_critical_p,
    block_bootstrap_mean_ci,
    normal_two_sided_p,
    wilson_interval,
)

BAR_MS = 300_000
SIDES = ("LONG", "SHORT")


@dataclass(frozen=True, slots=True)
class _Outcome:
    gross_long_bps: float
    long_mfe_bps: float
    long_mae_bps: float
    gross_short_bps: float
    short_mfe_bps: float
    short_mae_bps: float


def _validate_config(config: ScanConfig) -> tuple[int, ...]:
    try:
        d_from = date.fromisoformat(config.design_from)
        d_to = date.fromisoformat(config.design_to)
        h_from = date.fromisoformat(config.holdout_from)
        h_to = date.fromisoformat(config.holdout_to)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid date in config: {exc}") from exc
    if d_from > d_to:
        raise ValueError("design_from must be <= design_to")
    if h_from > h_to:
        raise ValueError("holdout_from must be <= holdout_to")
    horizons = tuple(sorted(set(config.horizons)))
    if not horizons or any(not isinstance(h, int) or h <= 0 for h in horizons):
        raise ValueError("horizons must be non-empty positive integers")
    if not math.isfinite(config.cost_bps) or config.cost_bps < 0.0:
        raise ValueError("cost_bps must be a finite number >= 0")
    if not isinstance(config.min_n, int) or config.min_n < 1:
        raise ValueError("min_n must be an integer >= 1")
    if not (0.0 < config.bh_q < 1.0):
        raise ValueError("bh_q must be in (0, 1)")
    if not isinstance(config.bootstrap_resamples, int) or config.bootstrap_resamples < 1:
        raise ValueError("bootstrap_resamples must be an integer >= 1")
    if not isinstance(config.seed, int):
        raise ValueError("seed must be an integer")
    if any(v is not None and (not isinstance(v, int) or v < 1) for v in (config.pairs_top_k, config.triples_top_k)):
        raise ValueError("pairs/triples top-k must be positive integers")
    if not isinstance(config.max_pairs, int) or config.max_pairs < 0:
        raise ValueError("--max-pairs must be nonnegative")
    if config.regime not in (None, "trend", "session"):
        raise ValueError(f"unsupported regime mode: {config.regime!r}")
    if config.regime is not None and config.regime_key is not None:
        raise ValueError("--regime and --regime-key are mutually exclusive")
    if config.regime_key is not None and not isinstance(config.regime_key, str):
        raise ValueError("regime_key must be a string")
    if config.regime_key is not None and config.regime_key == "":
        raise ValueError("regime_key must not be empty")
    if not math.isfinite(config.regime_lookback_days) or config.regime_lookback_days <= 0.0:
        raise ValueError("regime_lookback_days must be a finite number > 0")
    return horizons


def _outcome_arrays(columns: ColumnarBars, horizon: int, safety_check=lambda: None) -> dict[str, np.ndarray]:
    """Precompute forward outcomes for every bar at one horizon."""
    n = len(columns)
    if n == 0:
        empty = np.empty(0, dtype=np.float64)
        return {
            "valid": np.empty(0, dtype=bool),
            "gross_long": empty,
            "long_mfe": empty,
            "long_mae": empty,
            "short_mfe": empty,
            "short_mae": empty,
        }
    ts = columns.timestamps
    close = columns.close
    high = columns.high
    low = columns.low
    valid = np.isfinite(close) & (close > 0.0)
    max_high = np.full(n, -np.inf, dtype=np.float64)
    min_low = np.full(n, np.inf, dtype=np.float64)
    exit_close = np.full(n, np.nan, dtype=np.float64)
    for k in range(1, horizon + 1):
        safety_check()
        target = ts + k * BAR_MS
        j = np.searchsorted(ts, target)
        in_bounds = j < n
        j_clip = np.minimum(j, n - 1)
        ok = in_bounds & (ts[j_clip] == target)
        f_close = close[j_clip]
        f_high = high[j_clip]
        f_low = low[j_clip]
        ok = ok & np.isfinite(f_close) & (f_close > 0.0)
        ok = ok & np.isfinite(f_high) & np.isfinite(f_low)
        valid = valid & ok
        max_high = np.where(ok, np.maximum(max_high, f_high), max_high)
        min_low = np.where(ok, np.minimum(min_low, f_low), min_low)
        if k == horizon:
            exit_close = np.where(ok, f_close, exit_close)
    with np.errstate(divide="ignore", invalid="ignore"):
        gross_long = np.where(valid, (exit_close / close - 1.0) * 10_000.0, np.nan)
        long_mfe = np.where(valid, (max_high / close - 1.0) * 10_000.0, np.nan)
        long_mae = np.where(valid, (min_low / close - 1.0) * 10_000.0, np.nan)
        short_mfe = np.where(valid, (1.0 - min_low / close) * 10_000.0, np.nan)
        short_mae = np.where(valid, (1.0 - max_high / close) * 10_000.0, np.nan)
    return {
        "valid": valid,
        "gross_long": gross_long,
        "long_mfe": long_mfe,
        "long_mae": long_mae,
        "short_mfe": short_mfe,
        "short_mae": short_mae,
    }


def _outcome_at(outcomes: dict[str, np.ndarray], idx: int) -> _Outcome:
    gross_long = float(outcomes["gross_long"][idx])
    return _Outcome(
        gross_long_bps=gross_long,
        long_mfe_bps=float(outcomes["long_mfe"][idx]),
        long_mae_bps=float(outcomes["long_mae"][idx]),
        gross_short_bps=-gross_long,
        short_mfe_bps=float(outcomes["short_mfe"][idx]),
        short_mae_bps=float(outcomes["short_mae"][idx]),
    )


def _side_values(outcome: _Outcome, side: str) -> tuple[float, float, float]:
    if side == "LONG":
        return outcome.gross_long_bps, outcome.long_mfe_bps, outcome.long_mae_bps
    if side == "SHORT":
        return outcome.gross_short_bps, outcome.short_mfe_bps, outcome.short_mae_bps
    raise ValueError(f"unknown side: {side!r}")


def _select_events_columns(
    columns: ColumnarBars,
    outcomes: dict[str, np.ndarray],
    indices: np.ndarray,
    condition: Condition,
    horizon: int,
    safety_check=lambda: None,
) -> list[tuple[str, _Outcome]]:
    mask = condition_mask(columns, condition)
    safety_check()
    candidates = indices[mask[indices]]
    valid = outcomes["valid"]
    events: list[tuple[str, _Outcome]] = []
    last_signal_idx: int | None = None
    for offset, idx in enumerate(candidates.tolist()):
        if offset and offset % 2048 == 0:
            safety_check()
        if last_signal_idx is not None and idx < last_signal_idx + horizon:
            continue
        last_signal_idx = idx
        if not bool(valid[idx]):
            continue
        day = columns.day_names[int(columns.day_codes[idx])]
        events.append((day, _outcome_at(outcomes, idx)))
    return events


def _baseline_means_columns(
    columns: ColumnarBars,
    outcomes_by_horizon: dict[int, dict[str, np.ndarray]],
    indices: np.ndarray,
    horizons: Sequence[int],
    cost_bps: float,
) -> dict[tuple[int, str], float | None]:
    out: dict[tuple[int, str], float | None] = {}
    for horizon in horizons:
        outcomes = outcomes_by_horizon[horizon]
        valid = outcomes["valid"]
        gross_long = outcomes["gross_long"]
        nets: dict[str, list[float]] = {side: [] for side in SIDES}
        for idx in indices.tolist():
            if not bool(valid[idx]):
                continue
            gross = float(gross_long[idx])
            nets["LONG"].append(gross - cost_bps)
            nets["SHORT"].append(-gross - cost_bps)
        for side in SIDES:
            vals = nets[side]
            out[(horizon, side)] = float(np.mean(vals)) if vals else None
    return out


def baseline_mean_net_bps(
    bars: Sequence[Bar],
    *,
    horizon: int,
    side: str,
    window_from: str,
    window_to: str,
    cost_bps: float = 13.0,
) -> float | None:
    """Unconditional baseline mean net bps over all valid bars in the window."""
    if side not in SIDES:
        raise ValueError(f"unknown side: {side!r}")
    columns = columnar_from_bars(
        bars, design_from=window_from, design_to=window_to
    )
    outcomes = _outcome_arrays(columns, horizon)
    means = _baseline_means_columns(
        columns,
        {horizon: outcomes},
        window_indices(columns, window_from, window_to),
        (horizon,),
        float(cost_bps),
    )
    return means[(horizon, side)]


def _window_stats(
    events: Sequence[tuple[str, _Outcome]],
    side: str,
    *,
    cost_bps: float,
    resamples: int,
    seed: int,
) -> WindowStats:
    n = len(events)
    if n == 0:
        return WindowStats(
            n=0,
            mean_gross_bps=None,
            mean_net_bps=None,
            mfe_bps=None,
            mae_bps=None,
            hit_rate=None,
            hit_ci_low=None,
            hit_ci_high=None,
            ci_mean_low=None,
            ci_mean_high=None,
            p_value=None,
        )
    gross_vals: list[float] = []
    net_vals: list[float] = []
    mfe_vals: list[float] = []
    mae_vals: list[float] = []
    by_day: dict[str, list[float]] = defaultdict(list)
    for day, outcome in events:
        gross, mfe, mae = _side_values(outcome, side)
        net = gross - cost_bps
        gross_vals.append(gross)
        net_vals.append(net)
        mfe_vals.append(mfe)
        mae_vals.append(mae)
        by_day[day].append(net)
    mean_gross = float(np.mean(gross_vals))
    mean_net = float(np.mean(net_vals))
    hits = sum(1 for v in net_vals if v > 0.0)
    hit_rate = hits / n
    hit_low, hit_high = wilson_interval(hits, n)
    boot = block_bootstrap_mean_ci(by_day, resamples=resamples, seed=seed)
    p_value = normal_two_sided_p(mean_net, boot.se)
    return WindowStats(
        n=n,
        mean_gross_bps=mean_gross,
        mean_net_bps=mean_net,
        mfe_bps=float(np.mean(mfe_vals)),
        mae_bps=float(np.mean(mae_vals)),
        hit_rate=hit_rate,
        hit_ci_low=hit_low,
        hit_ci_high=hit_high,
        ci_mean_low=boot.low,
        ci_mean_high=boot.high,
        p_value=p_value,
    )


def _sign(value: float | None) -> int:
    if value is None or not math.isfinite(value) or value == 0.0:
        return 0
    return 1 if value > 0.0 else -1


def is_survivor(evidence: SurvivorEvidence, min_n: int) -> bool:
    """S6 survivor rule: design significant + holdout replicated."""
    if not evidence.design_bh_significant:
        return False
    if evidence.design_mean_net_bps is None or evidence.design_mean_net_bps <= 0.0:
        return False
    if evidence.design_ci_mean_low is None or evidence.design_ci_mean_low <= 0.0:
        return False
    if evidence.holdout_n < min_n / 2.0:
        return False
    if evidence.holdout_mean_net_bps is None or evidence.holdout_mean_net_bps <= 0.0:
        return False
    design_sign = _sign(evidence.design_lift_bps)
    holdout_sign = _sign(evidence.holdout_lift_bps)
    if design_sign == 0 or holdout_sign == 0 or design_sign != holdout_sign:
        return False
    return True


def _row_sort_key(row: ScanRow) -> tuple[Any, ...]:
    base = (
        condition_sort_key(
            Condition(key=row.key, kind=row.kind, op=row.op, threshold=row.threshold)
        ),
        row.horizon,
        0 if row.side == "LONG" else 1,
    )
    if row.regime is None:
        return base
    return base + (row.regime,)


@dataclass(frozen=True, slots=True)
class _PendingRow:
    condition: Condition
    horizon: int
    side: str
    design: WindowStats
    design_baseline: float
    design_lift: float
    regime: str | None = None


def _run_scan_with_regimes(
    columns: ColumnarBars,
    config: ScanConfig,
    horizons: Sequence[int],
    frozen_conditions: Sequence[Condition],
    design_indices: np.ndarray,
    holdout_indices: np.ndarray,
    outcomes_by_horizon: dict[int, dict[str, np.ndarray]],
    safety_check: Any,
) -> ScanResult:
    if config.regime == "trend":
        assignment: RegimeAssignment = build_trend_regime_assignment(
            columns,
            design_from=config.design_from,
            design_to=config.design_to,
            lookback_days=config.regime_lookback_days,
        )
    elif config.regime == "session":
        assignment = build_session_regime_assignment(columns)
    elif config.regime_key is not None:
        assignment = build_key_regime_assignment(columns, key=config.regime_key)
    else:
        raise ValueError("regime mode not configured")

    none_mask = assignment.none_mask
    none_design = int(none_mask[design_indices].sum()) if design_indices.size else 0
    none_holdout = int(none_mask[holdout_indices].sum()) if holdout_indices.size else 0
    regime_labels = list(assignment.regimes)

    regime_design_indices: dict[str, np.ndarray] = {}
    regime_holdout_indices: dict[str, np.ndarray] = {}
    regime_counts: list[RegimeBarCount] = []
    for regime in regime_labels:
        safety_check()
        rmask = assignment.labels == regime
        d_idx = design_indices[rmask[design_indices]]
        h_idx = holdout_indices[rmask[holdout_indices]]
        regime_design_indices[regime] = d_idx
        regime_holdout_indices[regime] = h_idx
        regime_counts.append(
            RegimeBarCount(
                regime=regime,
                design_bars=int(len(d_idx)),
                holdout_bars=int(len(h_idx)),
            )
        )

    regime_design_baselines: dict[str, dict[tuple[int, str], float | None]] = {}
    regime_holdout_baselines: dict[str, dict[tuple[int, str], float | None]] = {}
    regime_baseline_rows: list[RegimeBaselineRow] = []
    for regime in regime_labels:
        safety_check()
        d_idx = regime_design_indices[regime]
        h_idx = regime_holdout_indices[regime]
        db = _baseline_means_columns(
            columns, outcomes_by_horizon, d_idx, horizons, config.cost_bps
        )
        hb = _baseline_means_columns(
            columns, outcomes_by_horizon, h_idx, horizons, config.cost_bps
        )
        regime_design_baselines[regime] = db
        regime_holdout_baselines[regime] = hb
        for horizon in horizons:
            valid = outcomes_by_horizon[horizon]["valid"]
            valid_design = int(valid[d_idx].sum()) if d_idx.size else 0
            valid_holdout = int(valid[h_idx].sum()) if h_idx.size else 0
            for side in SIDES:
                regime_baseline_rows.append(
                    RegimeBaselineRow(
                        regime=regime,
                        window="design",
                        horizon=horizon,
                        side=side,
                        valid_bars=valid_design,
                        baseline_mean_net_bps=db[(horizon, side)],
                    )
                )
                regime_baseline_rows.append(
                    RegimeBaselineRow(
                        regime=regime,
                        window="holdout",
                        horizon=horizon,
                        side=side,
                        valid_bars=valid_holdout,
                        baseline_mean_net_bps=hb[(horizon, side)],
                    )
                )

    pending: list[_PendingRow] = []
    for regime in regime_labels:
        safety_check()
        d_idx = regime_design_indices[regime]
        if d_idx.size == 0:
            continue
        for condition in frozen_conditions:
            safety_check()
            for horizon in horizons:
                safety_check()
                design_events = _select_events_columns(
                    columns,
                    outcomes_by_horizon[horizon],
                    d_idx,
                    condition,
                    horizon,
                    safety_check,
                )
                if len(design_events) < config.min_n:
                    continue
                for side in SIDES:
                    design_stats = _window_stats(
                        design_events,
                        side,
                        cost_bps=config.cost_bps,
                        resamples=config.bootstrap_resamples,
                        seed=config.seed,
                    )
                    baseline = regime_design_baselines[regime][(horizon, side)]
                    assert baseline is not None
                    pending.append(
                        _PendingRow(
                            condition=condition,
                            horizon=horizon,
                            side=side,
                            design=design_stats,
                            design_baseline=float(baseline),
                            design_lift=float(design_stats.mean_net_bps) - float(baseline),
                            regime=regime,
                        )
                    )

    p_values = [
        float(item.design.p_value) if item.design.p_value is not None else 1.0
        for item in pending
    ]
    q_values = benjamini_hochberg(p_values, q=config.bh_q) if pending else []
    bh_threshold = bh_critical_p(p_values, q=config.bh_q) if pending else None
    q_by_index = {i: q_values[i] for i in range(len(q_values))}

    # Pending LONG/SHORT rows are adjacent; keep only their shared events.
    previous_key = None
    holdout_events = []
    rows: list[ScanRow] = []
    for i, item in enumerate(pending):
        safety_check()
        q_value = float(q_by_index[i])
        bh_sig = q_value <= config.bh_q
        cond = item.condition
        regime = item.regime
        assert regime is not None
        cache_key = (id(cond), item.horizon, regime)
        if cache_key != previous_key:
            holdout_events.clear()
            holdout_events = _select_events_columns(
                columns, outcomes_by_horizon[item.horizon],
                regime_holdout_indices[regime], cond, item.horizon, safety_check,
            )
            previous_key = cache_key
        holdout_stats = _window_stats(
            holdout_events,
            item.side,
            cost_bps=config.cost_bps,
            resamples=config.bootstrap_resamples,
            seed=config.seed,
        )
        holdout_baseline = regime_holdout_baselines[regime][(item.horizon, item.side)]
        if (
            holdout_stats.n > 0
            and holdout_stats.mean_net_bps is not None
            and holdout_baseline is not None
        ):
            holdout_lift = float(holdout_stats.mean_net_bps) - float(holdout_baseline)
        else:
            holdout_lift = None
        evidence = SurvivorEvidence(
            design_bh_significant=bh_sig,
            design_mean_net_bps=item.design.mean_net_bps,
            design_ci_mean_low=item.design.ci_mean_low,
            design_lift_bps=item.design_lift,
            holdout_n=holdout_stats.n,
            holdout_mean_net_bps=holdout_stats.mean_net_bps,
            holdout_lift_bps=holdout_lift,
        )
        survivor = is_survivor(evidence, config.min_n)
        rows.append(
            ScanRow(
                key=cond.key,
                kind=cond.kind,
                op=cond.op,
                threshold=cond.threshold,
                side=item.side,
                horizon=item.horizon,
                design_n=item.design.n,
                design_mean_gross_bps=float(item.design.mean_gross_bps),
                design_mean_net_bps=float(item.design.mean_net_bps),
                design_mfe_bps=float(item.design.mfe_bps),
                design_mae_bps=float(item.design.mae_bps),
                design_hit_rate=float(item.design.hit_rate),
                design_hit_ci_low=float(item.design.hit_ci_low),
                design_hit_ci_high=float(item.design.hit_ci_high),
                design_ci_mean_low=float(item.design.ci_mean_low),
                design_ci_mean_high=float(item.design.ci_mean_high),
                design_baseline_mean_net_bps=item.design_baseline,
                design_lift_bps=item.design_lift,
                design_p_value=float(item.design.p_value),
                design_q_value=q_value,
                design_bh_significant=bool(bh_sig),
                holdout_n=holdout_stats.n,
                holdout_mean_gross_bps=holdout_stats.mean_gross_bps,
                holdout_mean_net_bps=holdout_stats.mean_net_bps,
                holdout_mfe_bps=holdout_stats.mfe_bps,
                holdout_mae_bps=holdout_stats.mae_bps,
                holdout_hit_rate=holdout_stats.hit_rate,
                holdout_hit_ci_low=holdout_stats.hit_ci_low,
                holdout_hit_ci_high=holdout_stats.hit_ci_high,
                holdout_ci_mean_low=holdout_stats.ci_mean_low,
                holdout_ci_mean_high=holdout_stats.ci_mean_high,
                holdout_baseline_mean_net_bps=holdout_baseline,
                holdout_lift_bps=holdout_lift,
                survivor=survivor,
                regime=regime,
            )
        )

    rows.sort(key=_row_sort_key)
    survivors_sorted = sorted(
        [r for r in rows if r.survivor],
        key=lambda r: (
            -(r.holdout_mean_net_bps if r.holdout_mean_net_bps is not None else -math.inf),
            _row_sort_key(r),
        ),
    )
    rank_by_key: dict[tuple[Any, ...], int] = {}
    for rank, row in enumerate(survivors_sorted, start=1):
        rank_by_key[_row_sort_key(row)] = rank
    ranked_rows = tuple(
        replace(row, holdout_rank=rank_by_key.get(_row_sort_key(row)))
        for row in rows
    )
    return ScanResult(
        rows=ranked_rows,
        family_size=len(ranked_rows),
        bh_q=config.bh_q,
        bh_p_threshold=bh_threshold,
        regime_mode=assignment.mode,
        regime_key=assignment.key,
        regime_lookback_days=assignment.lookback_days,
        regime_thresholds=assignment.thresholds,
        regime_bar_counts=tuple(regime_counts),
        regime_baselines=tuple(regime_baseline_rows),
        none_design_bars=none_design,
        none_holdout_bars=none_holdout,
    )


def _run_single_scan_from_columns(
    columns: ColumnarBars,
    config: ScanConfig,
    conditions: Sequence[Condition] | None = None,
    *,
    safety_check: Any = lambda: None,
) -> ScanResult:
    """Run design + holdout evaluation over compact columns."""
    horizons = _validate_config(config)
    design_indices = window_indices(columns, config.design_from, config.design_to)
    holdout_indices = window_indices(columns, config.holdout_from, config.holdout_to)

    if conditions is None:
        conditions = build_conditions_from_columns(
            columns,
            design_from=config.design_from,
            design_to=config.design_to,
            min_n=config.min_n,
            safety_check=safety_check,
        )
    frozen_conditions = sorted(conditions, key=condition_sort_key)

    outcomes_by_horizon = {
        horizon: _outcome_arrays(columns, horizon, safety_check) for horizon in horizons
    }
    if config.regime is not None or config.regime_key is not None:
        return _run_scan_with_regimes(
            columns,
            config,
            horizons,
            frozen_conditions,
            design_indices,
            holdout_indices,
            outcomes_by_horizon,
            safety_check,
        )
    design_baselines = _baseline_means_columns(
        columns, outcomes_by_horizon, design_indices, horizons, config.cost_bps
    )
    holdout_baselines = _baseline_means_columns(
        columns, outcomes_by_horizon, holdout_indices, horizons, config.cost_bps
    )

    pending: list[_PendingRow] = []
    for condition in frozen_conditions:
        safety_check()
        for horizon in horizons:
            design_events = _select_events_columns(
                columns,
                outcomes_by_horizon[horizon],
                design_indices,
                condition,
                horizon,
                safety_check,
            )
            if len(design_events) < config.min_n:
                continue
            for side in SIDES:
                design_stats = _window_stats(
                    design_events,
                    side,
                    cost_bps=config.cost_bps,
                    resamples=config.bootstrap_resamples,
                    seed=config.seed,
                )
                baseline = design_baselines[(horizon, side)]
                assert baseline is not None
                pending.append(
                    _PendingRow(
                        condition=condition,
                        horizon=horizon,
                        side=side,
                        design=design_stats,
                        design_baseline=float(baseline),
                        design_lift=float(design_stats.mean_net_bps) - float(baseline),
                    )
                )

    p_values = [
        float(item.design.p_value) if item.design.p_value is not None else 1.0
        for item in pending
    ]
    q_values = benjamini_hochberg(p_values, q=config.bh_q) if pending else []
    bh_threshold = bh_critical_p(p_values, q=config.bh_q) if pending else None
    q_by_index = {i: q_values[i] for i in range(len(q_values))}

    # Pending LONG/SHORT rows are adjacent; keep only their shared events.
    previous_key = None
    holdout_events = []
    rows: list[ScanRow] = []
    for i, item in enumerate(pending):
        safety_check()
        q_value = float(q_by_index[i])
        bh_sig = q_value <= config.bh_q
        cond = item.condition
        cache_key = (id(cond), item.horizon)
        if cache_key != previous_key:
            holdout_events.clear()
            holdout_events = _select_events_columns(
                columns, outcomes_by_horizon[item.horizon], holdout_indices,
                cond, item.horizon, safety_check,
            )
            previous_key = cache_key
        holdout_stats = _window_stats(
            holdout_events,
            item.side,
            cost_bps=config.cost_bps,
            resamples=config.bootstrap_resamples,
            seed=config.seed,
        )
        holdout_baseline = holdout_baselines[(item.horizon, item.side)]
        if (
            holdout_stats.n > 0
            and holdout_stats.mean_net_bps is not None
            and holdout_baseline is not None
        ):
            holdout_lift = float(holdout_stats.mean_net_bps) - float(holdout_baseline)
        else:
            holdout_lift = None
        evidence = SurvivorEvidence(
            design_bh_significant=bh_sig,
            design_mean_net_bps=item.design.mean_net_bps,
            design_ci_mean_low=item.design.ci_mean_low,
            design_lift_bps=item.design_lift,
            holdout_n=holdout_stats.n,
            holdout_mean_net_bps=holdout_stats.mean_net_bps,
            holdout_lift_bps=holdout_lift,
        )
        survivor = is_survivor(evidence, config.min_n)
        rows.append(
            ScanRow(
                key=cond.key,
                kind=cond.kind,
                op=cond.op,
                threshold=cond.threshold,
                side=item.side,
                horizon=item.horizon,
                design_n=item.design.n,
                design_mean_gross_bps=float(item.design.mean_gross_bps),
                design_mean_net_bps=float(item.design.mean_net_bps),
                design_mfe_bps=float(item.design.mfe_bps),
                design_mae_bps=float(item.design.mae_bps),
                design_hit_rate=float(item.design.hit_rate),
                design_hit_ci_low=float(item.design.hit_ci_low),
                design_hit_ci_high=float(item.design.hit_ci_high),
                design_ci_mean_low=float(item.design.ci_mean_low),
                design_ci_mean_high=float(item.design.ci_mean_high),
                design_baseline_mean_net_bps=item.design_baseline,
                design_lift_bps=item.design_lift,
                design_p_value=float(item.design.p_value),
                design_q_value=q_value,
                design_bh_significant=bool(bh_sig),
                holdout_n=holdout_stats.n,
                holdout_mean_gross_bps=holdout_stats.mean_gross_bps,
                holdout_mean_net_bps=holdout_stats.mean_net_bps,
                holdout_mfe_bps=holdout_stats.mfe_bps,
                holdout_mae_bps=holdout_stats.mae_bps,
                holdout_hit_rate=holdout_stats.hit_rate,
                holdout_hit_ci_low=holdout_stats.hit_ci_low,
                holdout_hit_ci_high=holdout_stats.hit_ci_high,
                holdout_ci_mean_low=holdout_stats.ci_mean_low,
                holdout_ci_mean_high=holdout_stats.ci_mean_high,
                holdout_baseline_mean_net_bps=holdout_baseline,
                holdout_lift_bps=holdout_lift,
                survivor=survivor,
            )
        )

    rows.sort(key=_row_sort_key)
    survivors_sorted = sorted(
        [r for r in rows if r.survivor],
        key=lambda r: (
            -(r.holdout_mean_net_bps if r.holdout_mean_net_bps is not None else -math.inf),
            _row_sort_key(r),
        ),
    )
    rank_by_key: dict[tuple[Any, ...], int] = {}
    for rank, row in enumerate(survivors_sorted, start=1):
        rank_by_key[_row_sort_key(row)] = rank
    ranked_rows = tuple(
        replace(row, holdout_rank=rank_by_key.get(_row_sort_key(row)))
        for row in rows
    )
    return ScanResult(
        rows=ranked_rows,
        family_size=len(ranked_rows),
        bh_q=config.bh_q,
        bh_p_threshold=bh_threshold,
    )


def run_scan_from_columns(columns: ColumnarBars, config: ScanConfig,
                          conditions: Sequence[Condition] | None = None, *,
                          safety_check: Any = lambda: None) -> ScanResult:
    singles = _run_single_scan_from_columns(columns, config, conditions, safety_check=safety_check)
    if config.pairs_top_k is None and config.triples_top_k is None:
        return singles
    from backend_nautilus.analysis.edge_scan.combinations import evaluate_combinations
    return evaluate_combinations(columns, config, singles, safety_check)


def run_scan_from_bars(
    design_bars: Sequence[Bar],
    holdout_bars: Sequence[Bar],
    config: ScanConfig,
    conditions: Sequence[Condition] | None = None,
) -> ScanResult:
    """In-memory compatibility path: convert bars to columns and evaluate."""
    _validate_config(config)
    columns = columnar_from_bars(
        list(design_bars) + list(holdout_bars),
        design_from=config.design_from,
        design_to=config.design_to,
    )
    return run_scan_from_columns(columns, config, conditions=conditions)
