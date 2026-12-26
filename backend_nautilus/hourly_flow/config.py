"""Shared constants for the separate hourly flow indicator process."""
from __future__ import annotations

HOUR_MS = 3_600_000
DAY_MS = 86_400_000
SAMPLE_INTERVAL_MS = 30_000
BANDS = (1, 2, 3, 5)
TIER_USD = (10_000.0, 100_000.0, 1_000_000.0)
MIN_BAND_VALID_FRACTION = 0.7
STALE_AFTER_MS = 600_000
FINALIZE_GRACE_MS = 600_000
MODEL_SCORE_STALE_AFTER_MS = 2 * HOUR_MS + 30 * 60_000
MODEL_SCORE_RELATIVE_PATH = ("results", "multi_signal", "live", "score.json")
MODEL_HISTORY_RELATIVE_PATH = ("results", "multi_signal", "live", "model_history.jsonl")
MODEL_POSITIONS_RELATIVE_PATH = ("results", "multi_signal", "live", "model_positions.jsonl")
MODEL_RESULTS_RELATIVE_PATH = ("results", "multi_signal", "live", "model_results.json")
MODEL_HISTORY_MAX_HOURS = 1440
DEFAULT_PAPER_BOT_ID = "btc_multi_signal_v1"
DEFAULT_PAPER_DISPLAY_NAME = "MAREA"
PAPER_ACCOUNTS = ("A", "B")
PAPER_BOT_ID_PATTERN = "^btc_multi_signal_v1$"
PAPER_STATE_STALE_AFTER_MS = 90_000
PAPER_EQUITY_MAX_HOURS = 2160
PAPER_EQUITY_MAX_POINTS = 2000
PAPER_EQUITY_MAX_BYTES = 48_000_000
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8003
CORS_ORIGINS = (
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:5174",
    "http://127.0.0.1:5174",
)
CORS_ORIGIN_REGEX = r"^http://(?:localhost|127\.0\.0\.1)(?::\d+)?$"
SYMBOL = "btcusdt"
POSITIONING_ENDPOINTS = (
    "openInterestHist",
    "topLongShortPositionRatio",
    "globalLongShortAccountRatio",
)
POSITIONING_BASE_URL = "https://fapi.binance.com/futures/data/"
