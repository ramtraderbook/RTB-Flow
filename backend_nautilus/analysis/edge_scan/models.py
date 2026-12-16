"""Data models for the edge-scan research tool."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np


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


@dataclass
class ColumnarBars:
    """Compact columnar representation of 5m bars for memory-bounded scans.

    Numeric values are float64 with NaN for missing/non-finite; booleans and
    categorical codes are int8/int32 with -1 for missing. Containers and
    excluded families never enter this representation.
    """

    timestamps: np.ndarray
    day_codes: np.ndarray
    day_names: tuple[str, ...]
    close: np.ndarray
    high: np.ndarray
    low: np.ndarray
    numeric: dict[str, np.ndarray] = field(default_factory=dict)
    boolean: dict[str, np.ndarray] = field(default_factory=dict)
    categorical: dict[str, tuple[np.ndarray, tuple[str, ...]]] = field(default_factory=dict)
    key_kinds: dict[str, str] = field(default_factory=dict)

    def __len__(self) -> int:
        return int(self.timestamps.shape[0])

    def day_code(self, day: str) -> int | None:
        try:
            return self.day_names.index(day)
        except ValueError:
            return None


@dataclass(frozen=True)
class RegimeAssignment:
    mode: str  # trend | key
    labels: np.ndarray  # object array; None means regime NONE
    regimes: tuple[str, ...]
    thresholds: tuple[float, float] | None = None
    lookback_days: float | None = None
    key: str | None = None

    @property
    def none_mask(self) -> np.ndarray:
        return np.fromiter(
            (value is None for value in self.labels),
            dtype=bool,
            count=len(self.labels),
        )


@dataclass(frozen=True)
class RegimeBarCount:
    regime: str
    design_bars: int
    holdout_bars: int


@dataclass(frozen=True)
class RegimeBaselineRow:
    regime: str
    window: str  # design | holdout
    horizon: int
    side: str
    valid_bars: int
    baseline_mean_net_bps: float | None


@dataclass(frozen=True)
class BootstrapCI:
    low: float
    high: float
    se: float


@dataclass(frozen=True, slots=True)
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
    regime: str | None = None
    regime_key: str | None = None
    regime_lookback_days: float = 3.0
    pairs_top_k: int | None = None
    triples_top_k: int | None = None
    max_pairs: int = 20000


@dataclass(frozen=True, slots=True)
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
    regime: str | None = None
    arity: int = 1
    key2: str | None = None
    op2: str | None = None
    threshold2: Any = None
    key3: str | None = None
    op3: str | None = None
    threshold3: Any = None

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
    regime_mode: str | None = None
    regime_key: str | None = None
    regime_lookback_days: float | None = None
    regime_thresholds: tuple[float, float] | None = None
    regime_bar_counts: tuple[RegimeBarCount, ...] = ()
    regime_baselines: tuple[RegimeBaselineRow, ...] = ()
    none_design_bars: int = 0
    none_holdout_bars: int = 0
    combinations_requested: bool = False

    @property
    def survivors(self) -> tuple[ScanRow, ...]:
        ranked = [r for r in self.rows if r.survivor]
        ranked.sort(key=lambda r: (r.holdout_rank is None, r.holdout_rank or 0))
        return tuple(ranked)
