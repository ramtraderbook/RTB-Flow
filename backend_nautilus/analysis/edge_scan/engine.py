"""Edge-scan evaluation engine (pure, deterministic)."""
from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date

import numpy as np

from backend_nautilus.analysis.edge_scan.conditions import (
    build_conditions,
    condition_holds,
    condition_sort_key,
)
from backend_nautilus.analysis.edge_scan.models import (
    Bar,
    Condition,
    ScanConfig,
    ScanResult,
    ScanRow,
    SurvivorEvidence,
    WindowStats,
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


@dataclass(frozen=True)
class _Outcome:
    gross_long_bps: float
    long_mfe_bps: float
    long_mae_bps: float
    gross_short_bps: float
    short_mfe_bps: float
    short_mae_bps: float


def _finite_positive(value: float | None) -> bool:
    return value is not None and math.isfinite(value) and value > 0.0


def _finite(value: float | None) -> bool:
    return value is not None and math.isfinite(value)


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
    return horizons


def _index_bars(bars: Sequence[Bar]) -> tuple[list[Bar], dict[int, int]]:
    ordered = sorted(bars, key=lambda b: b.timestamp_ms)
    ts_map: dict[int, int] = {}
    for idx, bar in enumerate(ordered):
        if bar.timestamp_ms in ts_map:
            raise ValueError(f"duplicate bar timestamp: {bar.timestamp_ms}")
        ts_map[bar.timestamp_ms] = idx
    return ordered, ts_map


def _forward_outcome(
    bars: Sequence[Bar], ts_map: dict[int, int], idx: int, horizon: int
) -> _Outcome | None:
    entry = bars[idx]
    if not _finite_positive(entry.close):
        return None
    entry_close = float(entry.close)
    highs: list[float] = []
    lows: list[float] = []
    exit_close: float | None = None
    for k in range(1, horizon + 1):
        f_idx = ts_map.get(entry.timestamp_ms + k * BAR_MS)
        if f_idx is None:
            return None
        f_bar = bars[f_idx]
        if not (_finite_positive(f_bar.close) and _finite(f_bar.high) and _finite(f_bar.low)):
            return None
        highs.append(float(f_bar.high))
        lows.append(float(f_bar.low))
        if k == horizon:
            exit_close = float(f_bar.close)
    assert exit_close is not None
    max_high = max(highs)
    min_low = min(lows)
    gross_long = (exit_close / entry_close - 1.0) * 10_000.0
    gross_short = -gross_long
    long_mfe = (max_high / entry_close - 1.0) * 10_000.0
    long_mae = (min_low / entry_close - 1.0) * 10_000.0
    short_mfe = (1.0 - min_low / entry_close) * 10_000.0
    short_mae = (1.0 - max_high / entry_close) * 10_000.0
    return _Outcome(
        gross_long_bps=gross_long,
        long_mfe_bps=long_mfe,
        long_mae_bps=long_mae,
        gross_short_bps=gross_short,
        short_mfe_bps=short_mfe,
        short_mae_bps=short_mae,
    )


def _window_indices(
    bars: Sequence[Bar], window_from: str, window_to: str
) -> list[int]:
    return [
        idx
        for idx, bar in enumerate(bars)
        if window_from <= bar.day <= window_to
    ]


def _select_events(
    bars: Sequence[Bar],
    ts_map: dict[int, int],
    window_indices: Sequence[int],
    condition: Condition,
    horizon: int,
) -> list[tuple[Bar, _Outcome]]:
    events: list[tuple[Bar, _Outcome]] = []
    last_signal_idx: int | None = None
    for idx in window_indices:
        bar = bars[idx]
        if not condition_holds(condition, bar):
            continue
        if last_signal_idx is not None and idx < last_signal_idx + horizon:
            continue
        last_signal_idx = idx
        outcome = _forward_outcome(bars, ts_map, idx, horizon)
        if outcome is not None:
            events.append((bar, outcome))
    return events


def _side_values(outcome: _Outcome, side: str) -> tuple[float, float, float]:
    if side == "LONG":
        return outcome.gross_long_bps, outcome.long_mfe_bps, outcome.long_mae_bps
    if side == "SHORT":
        return outcome.gross_short_bps, outcome.short_mfe_bps, outcome.short_mae_bps
    raise ValueError(f"unknown side: {side!r}")


def _baseline_means(
    bars: Sequence[Bar],
    ts_map: dict[int, int],
    window_indices: Sequence[int],
    horizons: Sequence[int],
    cost_bps: float,
) -> dict[tuple[int, str], float | None]:
    out: dict[tuple[int, str], float | None] = {}
    for horizon in horizons:
        nets: dict[str, list[float]] = {side: [] for side in SIDES}
        for idx in window_indices:
            outcome = _forward_outcome(bars, ts_map, idx, horizon)
            if outcome is None:
                continue
            for side in SIDES:
                gross, _, _ = _side_values(outcome, side)
                nets[side].append(gross - cost_bps)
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
    ordered, ts_map = _index_bars(bars)
    window = _window_indices(ordered, window_from, window_to)
    means = _baseline_means(ordered, ts_map, window, (horizon,), float(cost_bps))
    return means[(horizon, side)]


def _window_stats(
    events: Sequence[tuple[Bar, _Outcome]],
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
    for bar, outcome in events:
        gross, mfe, mae = _side_values(outcome, side)
        net = gross - cost_bps
        gross_vals.append(gross)
        net_vals.append(net)
        mfe_vals.append(mfe)
        mae_vals.append(mae)
        by_day[bar.day].append(net)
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
    return (
        condition_sort_key(
            Condition(key=row.key, kind=row.kind, op=row.op, threshold=row.threshold)
        ),
        row.horizon,
        0 if row.side == "LONG" else 1,
    )


@dataclass(frozen=True)
class _PendingRow:
    condition: Condition
    horizon: int
    side: str
    design: WindowStats
    design_baseline: float
    design_lift: float


def run_scan_from_bars(
    design_bars: Sequence[Bar],
    holdout_bars: Sequence[Bar],
    config: ScanConfig,
    conditions: Sequence[Condition] | None = None,
) -> ScanResult:
    """Run design + holdout evaluation over preloaded bars.

    Conditions are built (or taken as-is) from the design window only and kept
    frozen for the holdout window.
    """
    horizons = _validate_config(config)
    all_bars, ts_map = _index_bars(list(design_bars) + list(holdout_bars))
    design_indices = _window_indices(all_bars, config.design_from, config.design_to)
    holdout_indices = _window_indices(all_bars, config.holdout_from, config.holdout_to)

    if conditions is None:
        design_window_bars = [all_bars[idx] for idx in design_indices]
        conditions = build_conditions(design_window_bars, min_n=config.min_n)
    frozen_conditions = sorted(conditions, key=condition_sort_key)

    design_baselines = _baseline_means(
        all_bars, ts_map, design_indices, horizons, config.cost_bps
    )
    holdout_baselines = _baseline_means(
        all_bars, ts_map, holdout_indices, horizons, config.cost_bps
    )

    pending: list[_PendingRow] = []
    for condition in frozen_conditions:
        for horizon in horizons:
            design_events = _select_events(
                all_bars, ts_map, design_indices, condition, horizon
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

    # Cache holdout events per (condition, horizon) to avoid recomputing per side.
    holdout_cache: dict[tuple[int, int], list[tuple[Bar, _Outcome]]] = {}
    rows: list[ScanRow] = []
    for i, item in enumerate(pending):
        q_value = float(q_by_index[i])
        bh_sig = q_value <= config.bh_q
        cond = item.condition
        cache_key = (id(cond), item.horizon)
        if cache_key not in holdout_cache:
            holdout_cache[cache_key] = _select_events(
                all_bars, ts_map, holdout_indices, cond, item.horizon
            )
        holdout_events = holdout_cache[cache_key]
        holdout_stats = _window_stats(
            holdout_events,
            item.side,
            cost_bps=config.cost_bps,
            resamples=config.bootstrap_resamples,
            seed=config.seed,
        )
        holdout_baseline = holdout_baselines[(item.horizon, item.side)]
        if holdout_stats.n > 0 and holdout_stats.mean_net_bps is not None and holdout_baseline is not None:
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
        key=lambda r: (-(r.holdout_mean_net_bps if r.holdout_mean_net_bps is not None else -math.inf), _row_sort_key(r)),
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
