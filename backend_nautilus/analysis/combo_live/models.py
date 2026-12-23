"""Shared constants, configuration and errors for the BTC combo live logger."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

DEFAULT_STATE_DIR = Path('D:/RTB-Flow/results/combo_live')
DEFAULT_RESEARCH_ROOT = Path('D:/RTB-Flow/results/research_data/btcusdt')
DEFAULT_DATA_DIR = Path('D:/RTB-Flow/data')

MS_MINUTE = 60_000
MS_HOUR = 3_600_000
MS_DAY = 86_400_000
DAY_MINUTES = 1440
FUNDING_GRID_MS = 8 * MS_HOUR
FUNDING_GRID_TOLERANCE_MS = 60_000
FUNDING_RATE_CAP = 0.0075
METRIC_GRID_MS = 5 * MS_MINUTE

WEIGHT_DENOMINATOR = 4
COST_BPS = 6.5
ROUND_TRIP_COST_BPS = 13.0
WINDOW_DAYS = 180
FOUR_HOUR_HOURS = (0, 4, 8, 12, 16, 20)
COMPONENT_IDS = ('C1', 'C2', 'C3', 'C4')

S8_MIN_DAYS = 180
S8_MIN_TRADES = 120
S8_MAX_P = 0.10
S8_BLOCK_DAYS = 7
HEALTH_MAX_AGE_MS = 9 * 3_600_000


@dataclass(frozen=True)
class StoredPaths:
    """Read-only existing research inputs used by init and parity."""

    data_dir: Path
    extra_klines_dir: Path
    metrics_file: Path
    funding_file: Path
    premium_file: Path
    spot_1h_file: Path
    spot_prehistory_dir: Path
    external_dir: Path


def default_stored_paths() -> StoredPaths:
    root = DEFAULT_RESEARCH_ROOT
    return StoredPaths(
        data_dir=DEFAULT_DATA_DIR,
        extra_klines_dir=root / 'klines_1m',
        metrics_file=root / 'futures_metrics_5m.parquet',
        funding_file=root / 'funding_rates_2020_2026.json',
        premium_file=root / 'premium_index_1h.parquet',
        spot_1h_file=root / 'spot_klines_1h.parquet',
        spot_prehistory_dir=root / 'spot_klines_1m_grid',
        external_dir=root / 'external',
    )


@dataclass(frozen=True)
class LiveConfig:
    history_days: int = 200
    raw_days: int = 40
    recent_kline_days: int = 5
    max_attempts: int = 3
    request_timeout_s: float = 10.0
    backoff_s: float = 0.5
    clock_skew_ms: int = 30_000
    max_events_age_days: int = 450
    evaluate_draws: int = 10_000
    evaluate_seed: int = 12_345
    max_requests: int = 60
    outage_max_requests: int = 600
    pending_ratio_max_runs: int = 5
    pending_recompute_max_runs: int = 8


class LiveError(Exception):
    """Base error for the live logger."""


class LockError(LiveError):
    pass


class ChainError(LiveError):
    pass


class TornRecordError(ChainError):
    pass


class HistoryError(LiveError):
    pass


class TailIntegrityError(HistoryError):
    pass


class ClockSkewError(LiveError):
    pass


class TransportError(LiveError):
    pass


class FetchError(LiveError):
    pass


class RateLimitError(FetchError):
    def __init__(self, message: str = '', *, host: str = '',
                 status_code: int = 429,
                 retry_after_s: float | None = None):
        super().__init__(message)
        self.host = host
        self.status_code = int(status_code)
        self.retry_after_s = retry_after_s


class SchemaError(LiveError):
    pass


class FatalRunError(LiveError):
    pass
