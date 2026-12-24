"""Dataclasses for the read-only BTC zone + order-flow study."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path


@dataclass(frozen=True, slots=True)
class StudyPaths:
    data_dir: Path
    extra_klines_dir: Path | None
    footprint_dir: Path
    funding_file: Path


@dataclass(frozen=True, slots=True)
class Config:
    stage: str = 'discovery'
    # Internal synthetic-test overrides only; the CLI fixes the preregistered
    # stage ranges. They are intentionally excluded from the config fingerprint.
    stage_first: date | None = None
    stage_last: date | None = None
    null_draws: int = 5000
    bootstrap_draws: int = 10000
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
