"""LiveConfig — configuration for live paper trading via Nautilus TradingNode.

Analogous to BacktestConfig but for the continuous live mode (Fase 6.1a).

Notes:
- Paper execution defaults to native Nautilus path (nautilus_trade_fill via
  SandboxLiveExecClientFactory + SandboxExecutionClient/SimulatedExchange +
  YAMLSignalStrategy with execution_mode=nautilus_trade_fill). Native is the
  canonical path for paper (same as backtest nautilus_trade_fill validation).
- TradeSimulator (compat_fixed_slippage) is a legacy compat bridge retained
  ONLY for backtest regression baselines and specific tests. It MUST NOT be
  used for paper sessions (explicit default + routes/CLI enforcement).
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
        paper_maker_fee_rate: Simulated maker fee for the paper instrument
                         (0.0002 = 0.02%); distinct from taker so native LIMIT
                         bracket exits (if ever enabled in paper) match backtest.

        execution_mode:  "nautilus_trade_fill" (native Sandbox/SimulatedExchange path,
                         canonical default for paper) or "compat_fixed_slippage"
                         (legacy TradeSimulator bridge for backtest regression only).
                         Paper launches (CLI + /start) MUST use nautilus_trade_fill.
        live_mode:       If True, strategy runs in live/paper context (affects logging
                         and sub-component flags). Default True for paper paths.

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
    data_dir: str = "data"  # Relative to project root; resolved at use-site.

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
    # Group 5a fix: distinct maker fee for the paper instrument. Entries are
    # always taker (MARKET), so this was latent while paper pins
    # _native_bracket_exits=False (all exits are also MARKET => taker). But
    # backtest uses a distinct, LOWER maker fee (Binance maker ~0.02% vs taker
    # ~0.055%) for native LIMIT bracket exits (ADR-0009). If native LIMIT
    # bracket exits are ever enabled in paper, maker==taker here would
    # overcharge paper vs backtest — a silent PnL divergence. Defaults to the
    # Binance BTCUSDT-PERP maker fee (0.02%), NOT paper_fee_rate.
    paper_maker_fee_rate: float = 0.0002  # Maker fee rate (0.0002 = 0.02%); embedded in instrument

    # Execution carrier for paper (this SDD: nautilus-paper-native-same-path).
    # LiveConfig is the single source for paper path (CLI, routes, runner).
    # Default: native (nautilus_trade_fill) — same path validated in backtest.
    # live_mode=True signals live/paper context to strategy (vs backtest defaults).
    execution_mode: str = "nautilus_trade_fill"
    live_mode: bool = True

    # Binance connection
    environment: str = "LIVE"          # "LIVE" | "TESTNET"
    api_key: Optional[str] = None
    api_secret: Optional[str] = None

    # Testnet execution (WU 4.5 / SDD-4) — only active with --testnet-exec flag.
    # These fields are ignored in the default paper path.
    testnet_exec: bool = False
    # TESTNET_EXEC_ENABLED=true to allow real testnet orders; default False (dry-run scaffold).
    exec_enabled: bool = False
    # TESTNET_EXEC_DRY_RUN=false to allow actual submission; default True (log intent only).
    exec_dry_run: bool = True
    max_position_usdt: float = 500.0   # Maximum notional per order in USDT.
    max_daily_loss_usdt: float = 50.0  # Session daily-loss kill-switch cap in USDT.
    # use_reduce_only: demo-fapi may reject reduce-only on some order types.
    # Toggle to False if the testnet exchange rejects reduce-only exits.
    use_reduce_only: bool = True
    # TESTNET_MAX_LEVERAGE: ceiling enforced by ExecutionGate; default 20 so it
    # doesn't block normal operation while still providing a hard cap.  Must be
    # >= args.leverage or the startup check will hard-exit with a clear message.
    max_leverage: int = 20

    # Mainnet execution (WU1 / paso8-real-execution-cockpit) — only active with
    # --real/--mainnet-exec. Fields read ONLY MAINNET_* env vars, NEVER
    # TESTNET_*; no fallback between the two lanes (strict separation invariant).
    # Defaults are tighter than testnet (100 vs 500 USDT position, 25 vs 50
    # daily-loss, 3x vs 20x leverage) — real capital gets a smaller blast radius.
    mainnet_exec: bool = False
    # MAINNET_EXEC_ENABLED=true to allow real mainnet orders; default False.
    mainnet_exec_enabled: bool = False
    # MAINNET_EXEC_DRY_RUN=false to allow actual submission; default True (log intent only).
    mainnet_exec_dry_run: bool = True
    mainnet_max_position_usdt: float = 100.0   # Tighter than testnet's 500.0.
    mainnet_max_daily_loss_usdt: float = 25.0  # Tighter than testnet's 50.0.
    mainnet_max_leverage: int = 3              # Tighter than testnet's 20.
    mainnet_use_reduce_only: bool = True
    # MAINNET_EVIDENCE_PATH: sustained-testnet evidence JSON consumed by
    # validate_mainnet_evidence() before arming.
    mainnet_evidence_path: str = "logs/mainnet_evidence.json"
    # MAINNET_MIN_TESTNET_SESSIONS: minimum net-positive testnet sessions
    # required before mainnet may be armed.
    mainnet_min_testnet_sessions: int = 20

    # Observability
    state_file: str = "logs/live_paper_state.json"
    heartbeat_every: int = 60          # seconds; 0 = disabled
    log_level: str = "INFO"
    verbose: bool = False
    # Mainnet native protection lock (T4/S9): false by default, fail-closed
    # (only a clear "true" enables). Allows interval/on_change, FOK/IOC and
    # native brackets on the mainnet lane; opens none of the five gates.
    mainnet_native_protection_enabled: bool = False
    # Paper/testnet opt-in (live-native-brackets S3): manage SL/TP as native
    # reduce-only exchange orders like the backtest default (ADR-0009). Default
    # OFF keeps the bar-close exit heuristic; the mainnet lane refuses it. Last
    # field on purpose: positional LiveConfig(...) callers keep their meaning.
    native_bracket_exits: bool = False
