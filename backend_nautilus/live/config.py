"""LiveConfig — configuration for live paper trading via Nautilus TradingNode.

Analogous to BacktestConfig but for the continuous live mode (Fase 6.1a).

Notes:
- No exec_clients registered (paper mode via TradeSimulator).
- environment: "LIVE" uses Binance mainnet market data (no orders placed).
  "TESTNET" uses Binance Futures testnet market data (separate keys required).
- API key/secret are optional for market-data-only connections (lower rate limits).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class LiveConfig:
    """Configuration for Fase 6.1a live paper trading.

    Fields:
        strategy_name:   YAML strategy filename without extension.
        strategies_dir:  Absolute path to the YAML strategies directory.
        data_dir:        Historical data directory (for Actor seeds at startup).

        capital:         Initial paper capital in USDT.
        leverage:        Leverage multiplier (1-125).
        slippage_pct:    Simulated slippage per trade side (0.01 = 0.01%).
        taker_fee:       Simulated taker fee (0.00055 = 0.055%).

        environment:     "LIVE" (mainnet) or "TESTNET" (Binance Futures testnet).
                         TESTNET requires separate testnet API keys.
        api_key:         Binance API key (optional for market data only).
        api_secret:      Binance API secret (optional for market data only).

        state_file:      Path to persist/restore paper position state across restarts.
        heartbeat_every: Log heartbeat every N seconds (0 = disabled).
        log_level:       Python logging level string (INFO, DEBUG, WARNING).
        verbose:         If True, enable verbose Actor seeding output.
    """

    # Strategy
    strategy_name: str = ""
    strategies_dir: str = ""
    data_dir: str = "C:/Users/ramir/Desktop/RTB-Flow-v1.0/data"

    # Paper trading simulation
    capital: float = 500.0
    leverage: int = 5
    slippage_pct: float = 0.01       # Simulated slippage per trade side (0.01 = 0.01%)
    taker_fee: float = 0.00055       # Simulated taker fee (0.00055 = 0.055%)

    # Canonical paper-execution parameters (SDD-3 / ADR-003).
    # For SandboxExecutionClient (A'), fees are embedded in the instrument via
    # make_instrument(taker_fee=paper_fee_rate); paper_slippage_bps is 0 bps at
    # the exchange level (fills at market price, no directional adverse slippage).
    paper_slippage_bps: float = 0.0  # Adverse slippage in basis points (BUY: +bps, SELL: -bps)
    paper_fee_rate: float = 0.00055  # Taker fee rate (0.00055 = 0.055%); embedded in instrument

    # Binance connection
    environment: str = "LIVE"          # "LIVE" | "TESTNET"
    api_key: Optional[str] = None
    api_secret: Optional[str] = None

    # Observability
    state_file: str = "logs/live_paper_state.json"
    heartbeat_every: int = 60          # seconds; 0 = disabled
    log_level: str = "INFO"
    verbose: bool = False
