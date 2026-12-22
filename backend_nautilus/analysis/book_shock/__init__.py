"""Research-only BTC book-shock count-only pilot (never feeds signals or bots)."""
from .core import (
    BAND_BPS, DECISION_WAIT_MS, DEFAULT_STALE_MS, DEPLETED_RATIO, DROP_THRESHOLD,
    INTERVAL_MS, MATCH_THRESHOLD, MAX_WINDOW_MS, RECOVERED_RATIO, SecondFrame,
    aggregate_trades, classify_ratio, nominate_side, run_pilot,
)
from .runner import cli_main, run_bounded_pilot

__all__ = [
    "BAND_BPS", "DECISION_WAIT_MS", "DEFAULT_STALE_MS", "DEPLETED_RATIO",
    "DROP_THRESHOLD", "INTERVAL_MS", "MATCH_THRESHOLD", "MAX_WINDOW_MS",
    "RECOVERED_RATIO", "SecondFrame", "aggregate_trades", "classify_ratio",
    "cli_main", "nominate_side", "run_bounded_pilot", "run_pilot",
]
