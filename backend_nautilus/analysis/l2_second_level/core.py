"""Preregistered primitives for the second-level DOM + rolling-flow study.

Research only: measurements, no orders, no promotion. The frozen trigger uses
existing Replay actors fed by recorded bucketed depth and trades:

* ``DepthSnapshotActor`` publishes ``dom_imbalance_pct`` = 100 * (bid_total -
  ask_total) / (bid_total + ask_total) over the recorded $100-bucketed DOM
  (up to 20 buckets per side); positive means bid-heavy resting depth.
* ``AggressiveOrderTrackerActor`` publishes ``aggressive_rolling_5m`` on a
  250 ms sim-time throttle from trades (whale+large rolling 300 s volumes:
  ``buy_vol`` and ``sell_vol``).

Trigger: LONG = dom_imbalance_pct >= +threshold AND
``aggressive_rolling_5m.buy_vol > aggressive_rolling_5m.sell_vol``; SHORT is
the exact mirror (dom <= -threshold AND sell_vol > buy_vol). No value area,
zone, burst, or passive absorption.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import random
from typing import Any, Iterable, Mapping, Sequence

import numpy as np

SCHEMA_VERSION = 2
STUDY = "l2_second_level_imbalance"
HORIZONS_S: tuple[int, ...] = (1, 5, 30, 60, 300, 900)

WATCHED_KEYS: tuple[str, ...] = (
    "dom_imbalance_pct",
    "aggressive_rolling_5m",
)
IMBALANCE_THRESHOLDS: tuple[float, ...] = (15.0, 25.0)
LONG_SIDE = "LONG"
SHORT_SIDE = "SHORT"
ROLLING_KEY = "aggressive_rolling_5m"
ROLLING_NET_THRESHOLD_BTC = 0.0  # strict sign, the only exact mirror expressible

COOLDOWN_MS = 60_000
MAX_DAILY_TRADES = 100
MIN_DESIGN_EVENTS = 100
TAKER_FEE_BPS_PER_SIDE = 5.0       # 0.05 % per side
SLIPPAGE_BPS_PER_SIDE = 1.0        # 0.01 % per side (CLI default)
ROUNDTRIP_COST_BPS = 2.0 * (TAKER_FEE_BPS_PER_SIDE + SLIPPAGE_BPS_PER_SIDE)
BASELINE_SEED = 20261220
BOOTSTRAP_SEED = 20261221
BOOTSTRAP_RESAMPLES = 5000
FAMILY_ALPHA = 0.05
N_CONFIGURATIONS = 12
ALPHA_PER_CONFIGURATION = FAMILY_ALPHA / N_CONFIGURATIONS

DESIGN_DAYS: tuple[str, ...] = (
    "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18", "2026-12-19",
)
HOLDOUT_DAYS: tuple[str, ...] = ("2026-12-20", "2026-12-21", "2026-12-22")


@dataclass(frozen=True, slots=True)
class ExitProfile:
    name: str
    stop_loss_bps: float
    take_profit_bps: float
    max_hold_seconds: int
    score_horizon_s: int


@dataclass(frozen=True, slots=True)
class StudyConfig:
    config_id: str
    side: str
    threshold: float
    profile: str
    stop_loss_bps: float
    take_profit_bps: float
    max_hold_seconds: int
    score_horizon_s: int
    yaml_name: str

    @property
    def stop_loss_pct(self) -> float:
        return self.stop_loss_bps / 100.0

    @property
    def take_profit_pct(self) -> float:
        return self.take_profit_bps / 100.0


EXIT_PROFILES: tuple[ExitProfile, ...] = (
    ExitProfile("fast", 20.0, 30.0, 300, 300),
    ExitProfile("medium", 30.0, 50.0, 900, 900),
    ExitProfile("wide", 40.0, 80.0, 1800, 900),
)


def _yaml_name(side: str, threshold: float, profile: str) -> str:
    if threshold == 15.0 and profile == "fast":
        if side == LONG_SIDE:
            return "research_l2_second_level_imbalance_long"
        return "research_l2_second_level_imbalance_short"
    side_tag = "long" if side == LONG_SIDE else "short"
    return f"research_l2_dom_imbalance_{side_tag}_t{int(threshold)}_{profile}"


def _build_configurations() -> tuple[StudyConfig, ...]:
    out: list[StudyConfig] = []
    for side in (LONG_SIDE, SHORT_SIDE):
        for threshold in IMBALANCE_THRESHOLDS:
            for profile in EXIT_PROFILES:
                config_id = (
                    f"{side.lower()}_t{int(threshold)}_{profile.name}"
                )
                out.append(StudyConfig(
                    config_id=config_id,
                    side=side,
                    threshold=threshold,
                    profile=profile.name,
                    stop_loss_bps=profile.stop_loss_bps,
                    take_profit_bps=profile.take_profit_bps,
                    max_hold_seconds=profile.max_hold_seconds,
                    score_horizon_s=profile.score_horizon_s,
                    yaml_name=_yaml_name(side, threshold, profile.name),
                ))
    return tuple(out)


CONFIGURATIONS: tuple[StudyConfig, ...] = _build_configurations()


@dataclass(frozen=True, slots=True)
class TriggerEvent:
    ts_ms: int
    side: str
    price: float
    source: str
    threshold: float = 15.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "ts_ms": int(self.ts_ms),
            "side": self.side,
            "price": float(self.price),
            "source": self.source,
            "threshold": float(self.threshold),
        }


def _finite_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float)) and not isinstance(value, bool)
        and math.isfinite(value)
    )


def trigger_matches(side: str, values: Mapping[str, Any], threshold: float) -> bool:
    """Evaluate the frozen trigger signs/units for one side and threshold."""
    if not _finite_number(threshold) or threshold <= 0:
        raise ValueError("threshold must be positive finite")
    dom = values.get("dom_imbalance_pct")
    if not _finite_number(dom):
        return False
    rolling = values.get(ROLLING_KEY)
    if not isinstance(rolling, Mapping):
        return False
    buy_vol = rolling.get("buy_vol")
    sell_vol = rolling.get("sell_vol")
    if not (_finite_number(buy_vol) and _finite_number(sell_vol)):
        return False
    buy = float(buy_vol)
    sell = float(sell_vol)
    if side == LONG_SIDE:
        return float(dom) >= float(threshold) and buy > sell
    if side == SHORT_SIDE:
        return float(dom) <= -float(threshold) and sell > buy
    raise ValueError(f"unknown side: {side!r}")


def values_equal(previous: Any, current: Any) -> bool:
    """on_change comparison: None==None, NaN==NaN, any value/type diff changes."""
    if previous is None or current is None:
        return previous is None and current is None
    if type(previous) is not type(current):
        return False
    if isinstance(previous, float):
        if math.isnan(previous) and math.isnan(current):
            return True
        return previous == current
    if isinstance(previous, list):
        return len(previous) == len(current) and all(
            values_equal(p, c) for p, c in zip(previous, current)
        )
    if isinstance(previous, dict):
        return previous.keys() == current.keys() and all(
            values_equal(previous[key], current[key]) for key in previous
        )
    return previous == current


class AdmissionState:
    """Per-(side, threshold) cooldown and daily counter."""

    def __init__(
        self,
        *,
        cooldown_ms: int = COOLDOWN_MS,
        max_daily_trades: int = MAX_DAILY_TRADES,
    ) -> None:
        self.cooldown_ms = int(cooldown_ms)
        self.max_daily_trades = int(max_daily_trades)
        self._last: dict[tuple[str, float], int] = {}
        self._count: dict[tuple[str, float], int] = {}

    def admit(self, event: TriggerEvent) -> bool:
        if event.side not in (LONG_SIDE, SHORT_SIDE):
            raise ValueError(f"unknown trigger side: {event.side!r}")
        key = (event.side, float(event.threshold))
        last = self._last.get(key)
        if last is not None and event.ts_ms - last < self.cooldown_ms:
            return False
        count = self._count.get(key, 0)
        if count >= self.max_daily_trades:
            return False
        self._last[key] = int(event.ts_ms)
        self._count[key] = count + 1
        return True


def admit_triggers(
    events: Iterable[TriggerEvent],
    *,
    cooldown_ms: int = COOLDOWN_MS,
    max_daily_trades: int = MAX_DAILY_TRADES,
) -> list[TriggerEvent]:
    state = AdmissionState(
        cooldown_ms=cooldown_ms, max_daily_trades=max_daily_trades,
    )
    admitted: list[TriggerEvent] = []
    for event in sorted(events, key=lambda item: (item.ts_ms, item.side, item.threshold)):
        if state.admit(event):
            admitted.append(event)
    return admitted


def _baseline_seed(seed: int, day_ordinal: int) -> int:
    return (int(seed) * 1_000_003) ^ (int(day_ordinal) * 9_176 + 17)


def baseline_timestamps(
    trigger_times_ms: Sequence[int],
    day_ordinal: int,
    seed: int = BASELINE_SEED,
) -> list[int]:
    """One deterministic whole-second baseline per trigger in the same UTC minute."""
    rng = random.Random(_baseline_seed(seed, day_ordinal))
    out: list[int] = []
    for value in trigger_times_ms:
        minute_start = (int(value) // 60_000) * 60_000
        out.append(minute_start + rng.randrange(60) * 1000)
    return out


def _normalize_gaps(gap_intervals: Any) -> np.ndarray:
    if gap_intervals is None:
        return np.empty((0, 2), dtype=np.int64)
    if isinstance(gap_intervals, np.ndarray) and gap_intervals.size == 0:
        return np.empty((0, 2), dtype=np.int64)
    if not isinstance(gap_intervals, np.ndarray) and len(gap_intervals) == 0:
        return np.empty((0, 2), dtype=np.int64)
    array = np.asarray(gap_intervals, dtype=np.int64)
    if array.ndim == 1 and array.size == 2:
        array = array.reshape(1, 2)
    if array.ndim != 2 or array.shape[1] != 2:
        raise ValueError("gap_intervals must be (start_ms, end_ms) pairs")
    if bool((array[:, 0] > array[:, 1]).any()):
        raise ValueError("gap interval start must not exceed end")
    return array


def _gap_crosses(trigger_ms: int, horizon_end_ms: int, gaps: np.ndarray) -> bool:
    if gaps.shape[0] == 0:
        return False
    return bool(((gaps[:, 0] < horizon_end_ms) & (gaps[:, 1] > trigger_ms)).any())


def forward_return(
    trigger_ts_ms: int,
    side: str,
    trade_ts_ms: np.ndarray,
    trade_prices: np.ndarray,
    gap_intervals: Any,
    horizon_s: int,
    *,
    day_end_ms: int | None = None,
) -> dict[str, Any]:
    """Gross/net forward return strictly after the trigger event.

    Entry is the first trade with timestamp strictly greater than the trigger
    event timestamp. The horizon price is the last trade at or before
    ``trigger_ts_ms + horizon_s * 1000``. A gap interval overlapping the
    forward window, no entry/observation, or a horizon reaching the UTC day
    end censors the observation.
    """
    if side not in (LONG_SIDE, SHORT_SIDE):
        raise ValueError(f"unknown side: {side!r}")
    if horizon_s <= 0:
        raise ValueError("horizon_s must be positive")
    trigger = int(trigger_ts_ms)
    end = trigger + int(horizon_s) * 1000
    if day_end_ms is not None and end >= int(day_end_ms):
        return {"status": "censored_day_end", "horizon_s": int(horizon_s)}
    gaps = _normalize_gaps(gap_intervals)
    if _gap_crosses(trigger, end, gaps):
        return {"status": "censored_gap", "horizon_s": int(horizon_s)}
    entry_index = int(np.searchsorted(trade_ts_ms, trigger, side="right"))
    horizon_index = int(np.searchsorted(trade_ts_ms, end, side="right")) - 1
    if (
        entry_index >= len(trade_ts_ms)
        or horizon_index < entry_index
        or horizon_index < 0
    ):
        return {"status": "censored_no_trade", "horizon_s": int(horizon_s)}
    entry_price = float(trade_prices[entry_index])
    horizon_price = float(trade_prices[horizon_index])
    if not (math.isfinite(entry_price) and entry_price > 0
            and math.isfinite(horizon_price) and horizon_price > 0):
        return {"status": "censored_invalid_price", "horizon_s": int(horizon_s)}
    sign = 1.0 if side == LONG_SIDE else -1.0
    gross_bps = sign * (horizon_price - entry_price) / entry_price * 10_000.0
    return {
        "status": "ok",
        "horizon_s": int(horizon_s),
        "entry_ts_ms": int(trade_ts_ms[entry_index]),
        "entry_price": entry_price,
        "horizon_ts_ms": int(trade_ts_ms[horizon_index]),
        "horizon_price": horizon_price,
        "gross_bps": float(gross_bps),
        "net_bps": float(gross_bps - ROUNDTRIP_COST_BPS),
    }


def _empty_horizon_stats() -> dict[str, Any]:
    return {
        "trigger_n": 0,
        "trigger_ok": 0,
        "trigger_censored": 0,
        "trigger_censor_reasons": {},
        "trigger_gross_sum_bps": 0.0,
        "trigger_net_sum_bps": 0.0,
        "baseline_n": 0,
        "baseline_ok": 0,
        "baseline_censored": 0,
        "baseline_censor_reasons": {},
        "baseline_gross_sum_bps": 0.0,
    }


def _record_horizon(stats: dict[str, Any], result: dict[str, Any], *,
                    baseline: bool) -> None:
    prefix = "baseline" if baseline else "trigger"
    stats[f"{prefix}_n"] += 1
    if result["status"] == "ok":
        stats[f"{prefix}_ok"] += 1
        stats[f"{prefix}_gross_sum_bps"] += float(result["gross_bps"])
        if not baseline:
            stats["trigger_net_sum_bps"] += float(result["net_bps"])
    else:
        stats[f"{prefix}_censored"] += 1
        reasons = stats[f"{prefix}_censor_reasons"]
        reasons[result["status"]] = reasons.get(result["status"], 0) + 1


def stats_key(side: str, threshold: float) -> str:
    return f"{side}|{threshold:g}"


def build_day_report(
    day: str,
    admitted_by_key: Mapping[tuple[str, float], Sequence[TriggerEvent]],
    trade_ts_ms: Sequence[int] | np.ndarray,
    trade_prices: Sequence[float] | np.ndarray,
    gap_intervals: Any,
    *,
    day_ordinal: int,
    day_start_ms: int,
    seed: int = BASELINE_SEED,
    horizons_s: Sequence[int] = HORIZONS_S,
) -> dict[str, Any]:
    """Step A per-day forward returns and same-time-of-day baseline per key."""
    trade_ts = np.asarray(trade_ts_ms, dtype=np.int64)
    prices = np.asarray(trade_prices, dtype=np.float64)
    if trade_ts.ndim != 1 or prices.ndim != 1 or len(trade_ts) != len(prices):
        raise ValueError("trade timestamp/price arrays must be equal-length 1D")
    if len(trade_ts) > 1 and bool(np.any(np.diff(trade_ts) < 0)):
        raise ValueError("trade timestamps must be non-decreasing")
    gaps = _normalize_gaps(gap_intervals)
    day_end_ms = int(day_start_ms) + 86_400_000
    stats: dict[str, dict[str, dict[str, Any]]] = {}
    events_out: list[dict[str, Any]] = []
    total_events = 0
    for side, threshold in sorted(admitted_by_key):
        key = stats_key(side, threshold)
        key_stats = {str(h): _empty_horizon_stats() for h in horizons_s}
        events = sorted(admitted_by_key[(side, threshold)], key=lambda e: e.ts_ms)
        key_seed = int(seed) + (1000 if side == LONG_SIDE else 2000) + int(round(threshold * 10))
        baselines = baseline_timestamps(
            [event.ts_ms for event in events], day_ordinal, key_seed,
        )
        for event, baseline_ts in zip(events, baselines):
            total_events += 1
            for horizon in horizons_s:
                trigger_result = forward_return(
                    event.ts_ms, side, trade_ts, prices, gaps, horizon,
                    day_end_ms=day_end_ms,
                )
                baseline_result = forward_return(
                    baseline_ts, side, trade_ts, prices, gaps, horizon,
                    day_end_ms=day_end_ms,
                )
                _record_horizon(key_stats[str(horizon)], trigger_result, baseline=False)
                _record_horizon(key_stats[str(horizon)], baseline_result, baseline=True)
            events_out.append({
                "ts_ms": int(event.ts_ms),
                "side": side,
                "threshold": float(threshold),
                "source": event.source,
                "eval_price": float(event.price),
                "baseline_ts_ms": int(baseline_ts),
            })
        for horizon in horizons_s:
            item = key_stats[str(horizon)]
            item["trigger_gross_mean_bps"] = (
                item["trigger_gross_sum_bps"] / item["trigger_ok"]
                if item["trigger_ok"] else None
            )
            item["trigger_net_mean_bps"] = (
                item["trigger_net_sum_bps"] / item["trigger_ok"]
                if item["trigger_ok"] else None
            )
            item["baseline_gross_mean_bps"] = (
                item["baseline_gross_sum_bps"] / item["baseline_ok"]
                if item["baseline_ok"] else None
            )
        stats[key] = key_stats
    return {
        "schema_version": SCHEMA_VERSION,
        "study": STUDY,
        "day": day,
        "day_start_ms": int(day_start_ms),
        "seed": int(seed),
        "horizons_s": [int(h) for h in horizons_s],
        "admitted_events": total_events,
        "stats": stats,
        "events": events_out,
    }


def _bootstrap_quantile(
    values: Sequence[float], quantile: float, *,
    seed: int = BOOTSTRAP_SEED, resamples: int = BOOTSTRAP_RESAMPLES,
) -> float | None:
    if len(values) < 2 or resamples < 2:
        return None
    array = np.asarray(values, dtype=np.float64)
    if not bool(np.isfinite(array).all()):
        return None
    rng = np.random.default_rng(int(seed))
    indices = rng.integers(0, len(array), size=(int(resamples), len(array)))
    means = array[indices].mean(axis=1)
    return float(np.quantile(means, quantile))


def bootstrap_lower_bound(
    values: Sequence[float], *, alpha: float = ALPHA_PER_CONFIGURATION,
    seed: int = BOOTSTRAP_SEED, resamples: int = BOOTSTRAP_RESAMPLES,
) -> float | None:
    """Day-block bootstrap lower confidence bound at the family-adjusted alpha."""
    if not math.isfinite(alpha) or not (0 < alpha < 1):
        raise ValueError("alpha must be in (0, 1)")
    return _bootstrap_quantile(values, alpha, seed=seed, resamples=resamples)


def bootstrap_ci(
    values: Sequence[float], *, seed: int = BOOTSTRAP_SEED,
    resamples: int = BOOTSTRAP_RESAMPLES,
) -> tuple[float | None, float | None]:
    low = _bootstrap_quantile(values, 0.025, seed=seed, resamples=resamples)
    high = _bootstrap_quantile(values, 0.975, seed=seed, resamples=resamples)
    return low, high


def summarize_days(
    day_reports: Sequence[Mapping[str, Any]],
    *,
    seed: int = BOOTSTRAP_SEED,
) -> dict[str, Any]:
    """Pool per-day reports into all 12 configuration rows and horizon table."""
    if not day_reports:
        raise ValueError("at least one day report is required")
    days = sorted(day_reports, key=lambda report: str(report["day"]))
    keys = sorted({
        key for report in days for key in report["stats"]
    })
    horizon_rows: list[dict[str, Any]] = []
    key_horizon_stats: dict[tuple[str, int], dict[str, Any]] = {}
    for key in keys:
        side, threshold_text = key.split("|", 1)
        threshold = float(threshold_text)
        for horizon in HORIZONS_S:
            trigger_n = trigger_ok = baseline_n = baseline_ok = 0
            gross_sum = net_sum = baseline_sum = 0.0
            day_uplifts: list[float] = []
            for report in days:
                item = report["stats"].get(key, {}).get(str(horizon))
                if item is None:
                    continue
                trigger_n += int(item["trigger_n"])
                trigger_ok += int(item["trigger_ok"])
                baseline_n += int(item["baseline_n"])
                baseline_ok += int(item["baseline_ok"])
                gross_sum += float(item["trigger_gross_sum_bps"])
                net_sum += float(item["trigger_net_sum_bps"])
                baseline_sum += float(item["baseline_gross_sum_bps"])
                if item["trigger_ok"] and item["baseline_ok"]:
                    day_uplifts.append(
                        float(item["trigger_gross_sum_bps"]) / item["trigger_ok"]
                        - float(item["baseline_gross_sum_bps"]) / item["baseline_ok"]
                    )
            trigger_mean = gross_sum / trigger_ok if trigger_ok else None
            baseline_mean = baseline_sum / baseline_ok if baseline_ok else None
            net_mean = net_sum / trigger_ok if trigger_ok else None
            uplift = (
                trigger_mean - baseline_mean
                if trigger_mean is not None and baseline_mean is not None else None
            )
            ci_low, ci_high = bootstrap_ci(day_uplifts, seed=seed)
            adjusted_lower = bootstrap_lower_bound(day_uplifts, seed=seed)
            row = {
                "side": side,
                "threshold": threshold,
                "horizon_s": int(horizon),
                "trigger_n": trigger_n,
                "trigger_ok": trigger_ok,
                "trigger_censored": trigger_n - trigger_ok,
                "trigger_gross_mean_bps": trigger_mean,
                "trigger_net_mean_bps": net_mean,
                "baseline_n": baseline_n,
                "baseline_ok": baseline_ok,
                "baseline_censored": baseline_n - baseline_ok,
                "baseline_gross_mean_bps": baseline_mean,
                "uplift_bps": uplift,
                "uplift_ci_low_bps": ci_low,
                "uplift_ci_high_bps": ci_high,
                "adjusted_lower_bound_bps": adjusted_lower,
            }
            horizon_rows.append(row)
            key_horizon_stats[(key, int(horizon))] = row

    config_rows: list[dict[str, Any]] = []
    for config in CONFIGURATIONS:
        key = stats_key(config.side, config.threshold)
        base = key_horizon_stats.get((key, int(config.score_horizon_s)))
        if base is None:
            base = {
                "trigger_n": 0, "trigger_ok": 0, "trigger_censored": 0,
                "trigger_gross_mean_bps": None, "trigger_net_mean_bps": None,
                "baseline_n": 0, "baseline_ok": 0, "baseline_censored": 0,
                "baseline_gross_mean_bps": None, "uplift_bps": None,
                "uplift_ci_low_bps": None, "uplift_ci_high_bps": None,
                "adjusted_lower_bound_bps": None,
            }
        passed = bool(
            base["trigger_n"] >= MIN_DESIGN_EVENTS
            and base["trigger_gross_mean_bps"] is not None
            and base["trigger_gross_mean_bps"] > ROUNDTRIP_COST_BPS
            and base["adjusted_lower_bound_bps"] is not None
            and base["adjusted_lower_bound_bps"] > 0
        )
        config_rows.append({
            "config_id": config.config_id,
            "side": config.side,
            "threshold": config.threshold,
            "profile": config.profile,
            "yaml_name": config.yaml_name,
            "stop_loss_bps": config.stop_loss_bps,
            "take_profit_bps": config.take_profit_bps,
            "max_hold_seconds": config.max_hold_seconds,
            "score_horizon_s": config.score_horizon_s,
            **base,
            "passed_stage_a": passed,
        })
    passing = [row["config_id"] for row in config_rows if row["passed_stage_a"]]
    event_path = None
    if not passing:
        ranked = [
            row for row in config_rows
            if row["trigger_ok"] > 0 and row["trigger_gross_mean_bps"] is not None
        ]
        if ranked:
            best = max(ranked, key=lambda row: (
                row["trigger_gross_mean_bps"], -config_rows.index(row),
            ))
            event_path = best["config_id"]
    return {
        "schema_version": SCHEMA_VERSION,
        "study": STUDY,
        "days": [str(report["day"]) for report in days],
        "seed": int(seed),
        "roundtrip_cost_bps": float(ROUNDTRIP_COST_BPS),
        "family_alpha": FAMILY_ALPHA,
        "configurations": N_CONFIGURATIONS,
        "alpha_per_configuration": ALPHA_PER_CONFIGURATION,
        "horizon_rows": horizon_rows,
        "configs": config_rows,
        "selected_for_step_b": passing,
        "event_path_check_config": event_path,
    }


def _fmt(value: Any, digits: int = 2) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:+.{digits}f}"
    return str(value)


def render_markdown(summary: Mapping[str, Any]) -> str:
    lines = [
        "# DOM imbalance + rolling aggressive flow — Step A design summary",
        "",
        "Research only (SCREENING, non-promotable). "
        f"Days: {', '.join(summary['days'])}. "
        f"Net = gross - {summary['roundtrip_cost_bps']:.1f} bps round trip. "
        f"Family alpha={summary['family_alpha']} over "
        f"{summary['configurations']} configurations "
        f"(per-config alpha={summary['alpha_per_configuration']:.6f}).",
        "",
        "| Config | Side | Threshold | Profile | Score horizon (s) | n | "
        "Gross (bps) | Net (bps) | Baseline (bps) | Uplift (bps) | "
        "95% CI uplift | Adjusted lower | Step A pass |",
        "|---|---|---:|---|---:|---:|---:|---:|---:|---:|---|---:|---|",
    ]
    for row in summary["configs"]:
        low, high = row["uplift_ci_low_bps"], row["uplift_ci_high_bps"]
        ci = "n/a" if low is None or high is None else f"[{low:+.2f}, {high:+.2f}]"
        lines.append(
            f"| {row['config_id']} | {row['side']} | {row['threshold']:g} | "
            f"{row['profile']} | {row['score_horizon_s']} | {row['trigger_n']} | "
            f"{_fmt(row['trigger_gross_mean_bps'])} | "
            f"{_fmt(row['trigger_net_mean_bps'])} | "
            f"{_fmt(row['baseline_gross_mean_bps'])} | "
            f"{_fmt(row['uplift_bps'])} | {ci} | "
            f"{_fmt(row['adjusted_lower_bound_bps'])} | "
            f"{_fmt(row['passed_stage_a'])} |"
        )
    lines.append("")
    if summary["selected_for_step_b"]:
        lines.append(
            "Step B selection: " + ", ".join(summary["selected_for_step_b"])
        )
    elif summary["event_path_check_config"]:
        lines.append(
            "Step B event-path-only check (no Step A pass): "
            + str(summary["event_path_check_config"])
        )
    lines.append("")
    return "\n".join(lines)


__all__ = [
    "ALPHA_PER_CONFIGURATION", "BASELINE_SEED", "BOOTSTRAP_RESAMPLES",
    "BOOTSTRAP_SEED", "CONFIGURATIONS", "COOLDOWN_MS", "DESIGN_DAYS",
    "EXIT_PROFILES", "ExitProfile", "FAMILY_ALPHA", "HOLDOUT_DAYS",
    "HORIZONS_S", "IMBALANCE_THRESHOLDS", "LONG_SIDE", "MAX_DAILY_TRADES",
    "MIN_DESIGN_EVENTS", "N_CONFIGURATIONS", "ROUNDTRIP_COST_BPS",
    "SCHEMA_VERSION", "SHORT_SIDE", "SLIPPAGE_BPS_PER_SIDE", "STUDY",
    "StudyConfig", "TAKER_FEE_BPS_PER_SIDE", "TriggerEvent", "WATCHED_KEYS",
    "AdmissionState", "admit_triggers", "baseline_timestamps",
    "bootstrap_ci", "bootstrap_lower_bound", "build_day_report",
    "render_markdown", "stats_key", "summarize_days", "trigger_matches",
    "values_equal",
]
