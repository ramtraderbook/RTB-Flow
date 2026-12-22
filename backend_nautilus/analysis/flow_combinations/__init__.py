"""Research-only catalog flow-combination screen (T1, S2-S8)."""
from __future__ import annotations

from backend_nautilus.analysis.flow_combinations.cli import cli_main
from backend_nautilus.analysis.flow_combinations.engine import (
    DecisionCoverage,
    KeyCoverage,
    MissingRequiredKeysError,
    RowResult,
    ScreenConfig,
    ScreenResult,
    run_screen,
)
from backend_nautilus.analysis.flow_combinations.klines import (
    KlineCoverage,
    MinuteGrid,
    load_klines_window,
)
from backend_nautilus.analysis.flow_combinations.protocol import (
    LAYERS,
    MECHANISMS,
    PRESET,
    ProtocolPreset,
    SOURCES,
    WINDOWS,
    old_benchmark_met,
    required_keys,
)
from backend_nautilus.analysis.flow_combinations.report import (
    CSV_COLUMNS,
    render_summary,
    write_outputs,
)

__all__ = [
    "CSV_COLUMNS",
    "DecisionCoverage",
    "KeyCoverage",
    "KlineCoverage",
    "LAYERS",
    "MECHANISMS",
    "MinuteGrid",
    "MissingRequiredKeysError",
    "PRESET",
    "ProtocolPreset",
    "RowResult",
    "SOURCES",
    "ScreenConfig",
    "ScreenResult",
    "WINDOWS",
    "cli_main",
    "load_klines_window",
    "old_benchmark_met",
    "render_summary",
    "required_keys",
    "run_screen",
    "write_outputs",
]
