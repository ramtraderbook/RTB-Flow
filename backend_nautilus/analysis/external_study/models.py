"""Shared dataclasses for the read-only BTC external-feature study."""
from __future__ import annotations

from dataclasses import dataclass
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
    stage: str = 'discovery'
    bootstrap_draws: int = 10_000
    timing_null_draws: int = 10_000
    seed: int = 12345
    cost_bps: float = 13.0
    min_free_ram_gb: float = 0.5
    max_rss_gb: float = 2.5
    low_priority: bool = False


@dataclass(slots=True)
class StudyResult:
    stage: str
    config: Config
    gates_payload: dict
    summary: str
    trades_rows: list[dict]
    per_year_rows: list[dict]
    neighbours_rows: list[dict]
    null_rows: list[dict]
    coverage_rows: list[dict]
