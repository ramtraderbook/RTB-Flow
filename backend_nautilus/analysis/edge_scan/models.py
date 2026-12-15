"""Data models for the edge-scan research tool."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Bar:
    """One 5m bar close registry snapshot."""

    timestamp_ms: int
    day: str  # UTC YYYY-MM-DD
    close: float | None
    high: float | None
    low: float | None
    values: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Condition:
    """A predeclared single-key condition."""

    key: str
    kind: str  # numeric | boolean | categorical
    op: str  # <= | >= | ==
    threshold: Any


@dataclass(frozen=True)
class BootstrapCI:
    low: float
    high: float
    se: float


@dataclass(frozen=True)
class WindowStats:
    n: int
    mean_gross_bps: float | None
    mean_net_bps: float | None
    mfe_bps: float | None
    mae_bps: float | None
    hit_rate: float | None
    hit_ci_low: float | None
    hit_ci_high: float | None
    ci_mean_low: float | None
    ci_mean_high: float | None
    p_value: float | None


@dataclass(frozen=True)
class SurvivorEvidence:
    design_bh_significant: bool
    design_mean_net_bps: float | None
    design_ci_mean_low: float | None
    design_lift_bps: float | None
    holdout_n: int
    holdout_mean_net_bps: float | None
    holdout_lift_bps: float | None


@dataclass(frozen=True)
class ScanConfig:
    design_from: str
    design_to: str
    holdout_from: str
    holdout_to: str
    horizons: tuple[int, ...] = (3, 6, 12)
    cost_bps: float = 13.0
    min_n: int = 60
    bh_q: float = 0.05
    bootstrap_resamples: int = 2000
    seed: int = 12345


@dataclass(frozen=True)
class ScanRow:
    key: str
    kind: str
    op: str
    threshold: Any
    side: str
    horizon: int

    design_n: int
    design_mean_gross_bps: float
    design_mean_net_bps: float
    design_mfe_bps: float
    design_mae_bps: float
    design_hit_rate: float
    design_hit_ci_low: float
    design_hit_ci_high: float
    design_ci_mean_low: float
    design_ci_mean_high: float
    design_baseline_mean_net_bps: float
    design_lift_bps: float
    design_p_value: float
    design_q_value: float
    design_bh_significant: bool

    holdout_n: int
    holdout_mean_gross_bps: float | None
    holdout_mean_net_bps: float | None
    holdout_mfe_bps: float | None
    holdout_mae_bps: float | None
    holdout_hit_rate: float | None
    holdout_hit_ci_low: float | None
    holdout_hit_ci_high: float | None
    holdout_ci_mean_low: float | None
    holdout_ci_mean_high: float | None
    holdout_baseline_mean_net_bps: float | None
    holdout_lift_bps: float | None
    survivor: bool
    holdout_rank: int | None = None

    @property
    def horizon_minutes(self) -> int:
        return self.horizon * 5

    @property
    def threshold_repr(self) -> str:
        from backend_nautilus.analysis.edge_scan.conditions import format_scalar

        return format_scalar(self.threshold)


@dataclass(frozen=True)
class ScanResult:
    rows: tuple[ScanRow, ...]
    family_size: int
    bh_q: float
    bh_p_threshold: float | None

    @property
    def survivors(self) -> tuple[ScanRow, ...]:
        ranked = [r for r in self.rows if r.survivor]
        ranked.sort(key=lambda r: (r.holdout_rank is None, r.holdout_rank or 0))
        return tuple(ranked)
