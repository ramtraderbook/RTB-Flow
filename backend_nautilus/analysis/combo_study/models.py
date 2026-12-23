"""Shared dataclasses for the read-only BTC combo study."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path


@dataclass(frozen=True, slots=True)
class StudyPaths:
    data_dir: Path
    extra_klines_dir: Path
    metrics_file: Path
    funding_file: Path
    premium_file: Path
    spot_1h_file: Path
    spot_prehistory_dir: Path
    external_dir: Path


@dataclass(frozen=True, slots=True)
class Config:
    first_day: date = date(2021, 3, 1)
    last_day: date = date(2026, 12, 20)
    bootstrap_draws: int = 10_000
    timing_null_draws: int = 10_000
    seed: int = 12345
    cost_bps: float = 6.5
    min_free_ram_gb: float = 0.5
    max_rss_gb: float = 2.5
    low_priority: bool = False


@dataclass(slots=True)
class StudyResult:
    config: Config
    gates_payload: dict
    summary: str
    daily_rows: list[dict] = field(default_factory=list)
    exposure_changes_rows: list[dict] = field(default_factory=list)
    components_rows: list[dict] = field(default_factory=list)
    per_year_rows: list[dict] = field(default_factory=list)
    null_rows: list[dict] = field(default_factory=list)
