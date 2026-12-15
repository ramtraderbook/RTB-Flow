"""Edge scan: conditional forward returns from Cribado registry snapshots.

Research-only module. It reads existing Nautilus Cribado cache snapshots
read-only and never feeds the Signal Engine or bots, and never writes to the
cache.
"""
from __future__ import annotations

from backend_nautilus.analysis.edge_scan.cli import cli_main
from backend_nautilus.analysis.edge_scan.conditions import (
    build_conditions,
    condition_holds,
    condition_sort_key,
    format_scalar,
)
from backend_nautilus.analysis.edge_scan.engine import (
    baseline_mean_net_bps,
    is_survivor,
    run_scan_from_bars,
    run_scan_from_columns,
)
from backend_nautilus.analysis.edge_scan.models import (
    Bar,
    BootstrapCI,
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
from backend_nautilus.analysis.edge_scan.report import (
    CSV_COLUMNS,
    render_csv,
    render_summary,
    write_outputs,
)
from backend_nautilus.analysis.edge_scan.source import (
    CacheCoverageError,
    CacheDayLoadError,
    WindowCoverage,
    check_cache_coverage,
    fill_missing_ohlc_from_klines,
    fill_missing_ohlc_from_klines_columns,
    load_bars_from_cache,
    stream_compact_bars,
)
from backend_nautilus.analysis.edge_scan.regimes import (
    build_key_regime_assignment,
    build_trend_regime_assignment,
    compute_trailing_return_bps,
)
from backend_nautilus.analysis.edge_scan.stats import (
    benjamini_hochberg,
    bh_critical_p,
    block_bootstrap_mean_ci,
    wilson_interval,
)

__all__ = [
    "Bar",
    "BootstrapCI",
    "CSV_COLUMNS",
    "CacheCoverageError",
    "CacheDayLoadError",
    "ColumnarBars",
    "Condition",
    "RegimeAssignment",
    "RegimeBarCount",
    "RegimeBaselineRow",
    "ScanConfig",
    "ScanResult",
    "ScanRow",
    "SurvivorEvidence",
    "WindowCoverage",
    "WindowStats",
    "baseline_mean_net_bps",
    "benjamini_hochberg",
    "bh_critical_p",
    "block_bootstrap_mean_ci",
    "build_conditions",
    "build_key_regime_assignment",
    "build_trend_regime_assignment",
    "check_cache_coverage",
    "cli_main",
    "compute_trailing_return_bps",
    "condition_holds",
    "condition_sort_key",
    "fill_missing_ohlc_from_klines",
    "fill_missing_ohlc_from_klines_columns",
    "format_scalar",
    "is_survivor",
    "load_bars_from_cache",
    "render_csv",
    "render_summary",
    "run_scan_from_bars",
    "run_scan_from_columns",
    "stream_compact_bars",
    "wilson_interval",
    "write_outputs",
]
