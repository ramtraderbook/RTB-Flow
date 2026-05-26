#!/usr/bin/env python3
"""Live paper trading entry point — Nautilus TradingNode (Fase 6.1a).

Runs the full Nautilus Actor pipeline + YAMLSignalStrategy continuously against
Binance Futures live market data. Fills are simulated by TradeSimulator (paper mode).
No real orders are sent to Binance.

Usage:
    python scripts/run_live_nautilus.py \\
        --strategy 05152026_diagnostic_vwap_tap_fidelity \\
        --testnet

    python scripts/run_live_nautilus.py \\
        --strategy 05142026_test_generator_manual_vah_position_only \\
        --capital 1000 --leverage 10

    python scripts/run_live_nautilus.py \\
        --strategy momentum_long \\
        --capital 500 --leverage 5

Stop with Ctrl+C (SIGTERM/SIGINT). Paper state is saved to logs/live_paper_state.json
on shutdown so capital and position survive restarts.

Notes:
  - Binance API key/secret are OPTIONAL for market data (--testnet or mainnet).
    Set BINANCE_API_KEY / BINANCE_API_SECRET env vars or in .env for better rate limits.
  - --testnet uses Binance Futures testnet (separate keys: BINANCE_TESTNET_API_KEY).
  - Requires .venv-nautilus Python:
      C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \\
          scripts/run_live_nautilus.py ...
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import signal
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

# ── Path setup ─────────────────────────────────────────────────────────────────
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(_SCRIPT_DIR)
NAUTILUS_ROOT = "C:/Users/ramir/Desktop/RTB-Flow-nautilus"

for _p in [NAUTILUS_ROOT, PROJECT_ROOT]:
    if _p in sys.path:
        sys.path.remove(_p)
sys.path.insert(0, NAUTILUS_ROOT)
sys.path.insert(0, PROJECT_ROOT)

# ── .env loader ────────────────────────────────────────────────────────────────

def _load_dotenv(project_root: str) -> None:
    """Simple .env loader — no external dependencies."""
    env_path = os.path.join(project_root, ".env")
    if not os.path.exists(env_path):
        return
    with open(env_path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val


# ── CLI ────────────────────────────────────────────────────────────────────────

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="RTB-Flow v1.0 — Nautilus live paper trading (Fase 6.1a)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Live mainnet market data, paper fills, 500 USDT capital
  python scripts/run_live_nautilus.py \\
      --strategy 05152026_diagnostic_vwap_tap_fidelity

  # Testnet market data (requires testnet API keys)
  python scripts/run_live_nautilus.py \\
      --strategy 05152026_diagnostic_vwap_tap_fidelity --testnet

  # Custom capital / leverage
  python scripts/run_live_nautilus.py \\
      --strategy momentum_long --capital 1000 --leverage 10

Stop with Ctrl+C. State saved to logs/live_paper_state.json on exit.

NOTE: Must be run with .venv-nautilus Python:
  C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \\
      scripts/run_live_nautilus.py ...
        """,
    )
    parser.add_argument(
        "--strategy", required=True,
        help="Strategy YAML name (without extension). Required.",
    )
    parser.add_argument(
        "--capital", type=float, default=500.0,
        help="Initial paper capital in USDT. Default: 500.",
    )
    parser.add_argument(
        "--leverage", type=int, default=5,
        help="Leverage multiplier. Default: 5.",
    )
    parser.add_argument(
        "--slippage-pct", type=float, default=0.01,
        help="Simulated slippage per trade side (%%). Default: 0.01.",
    )
    parser.add_argument(
        "--fees-pct", type=float, default=0.055,
        help="Taker fee percentage. Default: 0.055 (Binance futures taker).",
    )
    parser.add_argument(
        "--testnet", action="store_true",
        help="Connect to Binance Futures testnet. Requires testnet API keys.",
    )
    parser.add_argument(
        "--strategies-dir",
        default=os.path.join(PROJECT_ROOT, "backend", "signals", "strategies"),
        help="YAML strategies directory. Default: backend/signals/strategies/.",
    )
    parser.add_argument(
        "--data-dir", default=os.path.join(PROJECT_ROOT, "data"),
        help="Historical data directory for Actor seeds. Default: <root>/data.",
    )
    parser.add_argument(
        "--state-file",
        default=os.path.join(PROJECT_ROOT, "logs", "live_paper_state.json"),
        help="Path to paper state JSON (capital, position). Default: logs/live_paper_state.json.",
    )
    parser.add_argument(
        "--heartbeat", type=int, default=60,
        help="Log heartbeat every N seconds. 0 = disabled. Default: 60.",
    )
    parser.add_argument(
        "--verbose", "-v", action="store_true",
        help="Enable verbose logging (DEBUG level for backend_nautilus).",
    )
    return parser.parse_args()


# ── Strategy file validation ────────────────────────────────────────────────────

def _find_strategy_file(strategies_dir: str, name: str) -> str:
    """Return path to YAML, or exit with error."""
    for ext in (".yaml", ".yml"):
        path = os.path.join(strategies_dir, f"{name}{ext}")
        if os.path.exists(path):
            return path
    available = sorted(
        f.replace(".yaml", "").replace(".yml", "")
        for f in os.listdir(strategies_dir)
        if f.endswith((".yaml", ".yml"))
    )
    print(f"Error: strategy '{name}' not found in {strategies_dir}")
    print(f"Available: {available}")
    sys.exit(1)


# ── State persistence ──────────────────────────────────────────────────────────

def _load_state(state_file: str, default_capital: float) -> dict:
    """Load persisted paper state. Returns defaults if file not found or invalid."""
    if os.path.exists(state_file):
        try:
            with open(state_file, encoding="utf-8") as f:
                state = json.load(f)
            capital = float(state.get("capital", default_capital))
            position = state.get("position", None)
            strategy = state.get("strategy", "")
            logger = logging.getLogger(__name__)
            logger.info(
                "Loaded paper state: capital=%.2f strategy=%s position=%s",
                capital, strategy, position,
            )
            return {"capital": capital, "position": position, "strategy": strategy}
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "Could not load state from %s: %s — starting fresh", state_file, exc
            )
    return {"capital": default_capital, "position": None, "strategy": ""}


def _save_state(state_file: str, strategy: str, capital: float, position: Any) -> None:
    """Persist paper state to disk (best-effort)."""
    state = {
        "strategy": strategy,
        "capital": round(capital, 4),
        "position": position,
        "saved_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        os.makedirs(os.path.dirname(state_file), exist_ok=True)
        with open(state_file, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2, default=str)
        logging.getLogger(__name__).info(
            "Paper state saved: capital=%.2f position=%s", capital, position
        )
    except Exception as exc:
        logging.getLogger(__name__).warning("Could not save state to %s: %s", state_file, exc)


# ── Publisher thread (live snapshot for FastAPI/frontend) ─────────────────────

class _PublisherThread(threading.Thread):
    """Background daemon that writes live_state_snapshot.json every 500ms.

    Reads from strategy + registry (read-only). Atomic write via tmp-file rename
    so FastAPI never reads a partial file. Maintains its own equity_history buffer
    (TradeSimulator has no persistent equity curve).
    """

    _SNAPSHOT_FILE_TMP = os.path.join(PROJECT_ROOT, "logs", "live_state_snapshot.json.tmp")
    _SNAPSHOT_FILE = os.path.join(PROJECT_ROOT, "logs", "live_state_snapshot.json")
    _MAX_EQUITY_POINTS = 500
    _MAX_RECENT_TRADES = 10
    _INTERVAL_S = 0.5

    # Keys published to the indicators section of the snapshot.
    _INDICATOR_KEYS = [
        "ohlcv_close", "ohlcv_open", "ohlcv_high", "ohlcv_low",
        "vwap_session", "vwap_session_tap",
        "cvd_5m", "cvd_15m", "cvd_4h",
        "delta_net_5m", "delta_net_15m",
        "rsi_5m", "rsi_4h",
        "atr_5m", "atr_4h",
        "vah_4h", "val_4h", "vpoc_4h",
        "footprint_vpoc_4h",
        "oi_current", "oi_trend_4h",
        "vwap_weekly",
        "trapped_longs_active_4h", "trapped_shorts_active_4h",
    ]

    def __init__(
        self,
        strategy: Any,
        registry: Any,
        args: argparse.Namespace,
        start_ts: float,
        initial_capital: float,
    ) -> None:
        super().__init__(daemon=True, name="LivePublisher")
        self._strategy = strategy
        self._registry = registry
        self._args = args
        self._start_ts = start_ts
        self._initial_capital = initial_capital
        self._stop_event = threading.Event()
        self._log = logging.getLogger("live.publisher")
        self._equity_history: list[list] = []  # [[ts_ms, capital], ...]

    def _build_snapshot(self) -> dict:
        """Build the live state snapshot dict from current strategy/registry state."""
        now_ms = int(time.time() * 1000)
        uptime_s = int(time.time() - self._start_ts)

        try:
            sim = self._strategy._sim
            capital = float(sim.capital) if sim else self._initial_capital
            trade_history = list(sim.trade_history) if sim else []
        except Exception:
            capital = self._initial_capital
            trade_history = []

        # Maintain equity history buffer
        self._equity_history.append([now_ms, round(capital, 4)])
        if len(self._equity_history) > self._MAX_EQUITY_POINTS:
            self._equity_history = self._equity_history[-self._MAX_EQUITY_POINTS:]

        pnl_total = round(capital - self._initial_capital, 4)
        pnl_pct = round((pnl_total / self._initial_capital) * 100, 4) if self._initial_capital else 0.0

        # Position
        position_data = None
        try:
            pos = getattr(self._strategy, "_current_position", None)
            if pos is not None:
                side = str(getattr(pos, "side", "LONG"))
                entry_price = float(getattr(pos, "entry_price", 0.0))
                size_usdt = float(getattr(pos, "size_usdt", 0.0))
                entry_time_ms = float(getattr(pos, "entry_time_ms", 0.0))
                # Estimate unrealized PnL
                try:
                    price_now = float(self._registry.get("ohlcv_close") or 0.0)
                    if price_now and entry_price:
                        direction = 1.0 if side.upper() == "LONG" else -1.0
                        qty = size_usdt / entry_price
                        unrealized_pnl = round(qty * (price_now - entry_price) * direction, 4)
                    else:
                        unrealized_pnl = 0.0
                except Exception:
                    unrealized_pnl = 0.0
                position_data = {
                    "side": side,
                    "entry_price": entry_price,
                    "size_usdt": size_usdt,
                    "entry_time_ms": entry_time_ms,
                    "unrealized_pnl": unrealized_pnl,
                }
        except Exception:
            position_data = None

        # Recent trades (last N)
        recent_trades = []
        try:
            for t in trade_history[-self._MAX_RECENT_TRADES:]:
                recent_trades.append({
                    "side": str(getattr(t, "side", "")),
                    "entry_price": float(getattr(t, "entry_price", 0.0)),
                    "exit_price": float(getattr(t, "exit_price", 0.0)),
                    "size_usdt": float(getattr(t, "size_usdt", 0.0)),
                    "pnl_usdt": float(getattr(t, "pnl_usdt", 0.0)),
                    "pnl_pct": float(getattr(t, "pnl_pct", 0.0)),
                    "entry_time_ms": float(getattr(t, "entry_time_ms", 0.0)),
                    "exit_time_ms": float(getattr(t, "exit_time_ms", 0.0)),
                    "exit_reason": str(getattr(t, "exit_reason", "")),
                })
        except Exception:
            recent_trades = []

        # Indicators — read specific keys (thread-safe individual dict reads)
        indicators: dict = {}
        try:
            for key in self._INDICATOR_KEYS:
                val = self._registry.get(key)
                if val is not None:
                    try:
                        indicators[key] = float(val) if isinstance(val, (int, float)) else str(val)
                    except Exception:
                        indicators[key] = None
        except Exception:
            indicators = {}

        # Last signal
        last_signal = None
        try:
            sigs = self._strategy.signals
            if sigs:
                s = sigs[-1]
                last_signal = {
                    "type": str(getattr(s, "type", getattr(s, "signal_type", ""))),
                    "strategy": str(getattr(s, "strategy_name", "")),
                    "ts": float(getattr(s, "timestamp", 0.0)),
                    "price": float(getattr(s, "price", 0.0)),
                }
        except Exception:
            last_signal = None

        return {
            "status": "running",
            "strategy": self._args.strategy,
            "symbol": "BTCUSDT-PERP",
            "mode": "testnet" if self._args.testnet else "mainnet",
            "capital": round(capital, 4),
            "initial_capital": round(self._initial_capital, 4),
            "pnl_total": pnl_total,
            "pnl_pct": pnl_pct,
            "position": position_data,
            "equity_history": [list(p) for p in self._equity_history],
            "recent_trades": recent_trades,
            "indicators": indicators,
            "signals_today": len(trade_history),
            "last_signal": last_signal,
            "heartbeat_ts": now_ms,
            "uptime_s": uptime_s,
        }

    def run(self) -> None:
        os.makedirs(os.path.dirname(self._SNAPSHOT_FILE), exist_ok=True)
        while not self._stop_event.wait(self._INTERVAL_S):
            try:
                snapshot = self._build_snapshot()
                payload = json.dumps(snapshot, default=str)
                with open(self._SNAPSHOT_FILE_TMP, "w", encoding="utf-8") as f:
                    f.write(payload)
                os.replace(self._SNAPSHOT_FILE_TMP, self._SNAPSHOT_FILE)
            except Exception as exc:
                self._log.debug("Publisher error: %s", exc)

    def stop(self) -> None:
        """Signal stop and write offline status."""
        self._stop_event.set()
        try:
            offline = json.dumps({
                "status": "offline",
                "strategy": self._args.strategy,
                "heartbeat_ts": int(time.time() * 1000),
                "uptime_s": int(time.time() - self._start_ts),
            })
            with open(self._SNAPSHOT_FILE_TMP, "w", encoding="utf-8") as f:
                f.write(offline)
            os.replace(self._SNAPSHOT_FILE_TMP, self._SNAPSHOT_FILE)
        except Exception:
            pass


# ── Heartbeat thread ───────────────────────────────────────────────────────────

class _HeartbeatThread(threading.Thread):
    """Background thread that logs capital/position/price every N seconds."""

    def __init__(self, strategy: Any, registry: Any, interval: int) -> None:
        super().__init__(daemon=True, name="LiveHeartbeat")
        self._strategy = strategy
        self._registry = registry
        self._interval = interval
        self._stop_event = threading.Event()
        self._log = logging.getLogger("live.heartbeat")

    def run(self) -> None:
        while not self._stop_event.wait(self._interval):
            try:
                sim = self._strategy._sim
                price = self._registry.get("ohlcv_close") or self._registry.get("ohlcv_4h_close")
                capital = sim.capital if sim else 0.0
                position = getattr(self._strategy, "_current_position", None)
                pos_str = "FLAT"
                if position is not None:
                    side = getattr(position, "side", "?")
                    ep = getattr(position, "entry_price", 0.0)
                    pos_str = f"{side}@{ep:.2f}"
                self._log.info(
                    "[HEARTBEAT] capital=%.2f | position=%s | price=%s",
                    capital, pos_str, f"{price:.2f}" if price else "N/A",
                )
            except Exception as exc:
                self._log.debug("Heartbeat error: %s", exc)

    def stop(self) -> None:
        self._stop_event.set()


# ── Main ───────────────────────────────────────────────────────────────────────

def main() -> None:
    _load_dotenv(PROJECT_ROOT)
    args = parse_args()

    # ── Logging setup ──────────────────────────────────────────────────────────
    log_level = logging.DEBUG if args.verbose else logging.INFO
    logging.basicConfig(
        level=log_level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    # Suppress noisy Nautilus internal loggers unless verbose
    if not args.verbose:
        for noisy in ("nautilus_trader", "asyncio"):
            logging.getLogger(noisy).setLevel(logging.WARNING)

    log = logging.getLogger("live.main")

    # ── Validate strategy ──────────────────────────────────────────────────────
    strategy_path = _find_strategy_file(args.strategies_dir, args.strategy)
    log.info("Strategy: %s (%s)", args.strategy, strategy_path)

    # ── API keys ──────────────────────────────────────────────────────────────
    if args.testnet:
        # Testnet requires SEPARATE testnet keys (demo-fapi.binance.com).
        # NEVER fall back to production keys — they have different IP whitelists
        # and different auth domains. Without testnet-specific keys, run anonymous
        # (market data only via public endpoints).
        api_key = os.getenv("BINANCE_TESTNET_API_KEY") or None
        api_secret = os.getenv("BINANCE_TESTNET_API_SECRET") or None
        environment_str = "TESTNET"
    else:
        api_key = os.getenv("BINANCE_API_KEY") or None
        api_secret = os.getenv("BINANCE_API_SECRET") or None
        environment_str = "LIVE"

    if not api_key or not api_secret:
        log.warning(
            "No Binance API key/secret found — connecting for market data only "
            "(lower rate limits). Set BINANCE_%sAPI_KEY / BINANCE_%sAPI_SECRET in .env "
            "for better performance.",
            "TESTNET_" if args.testnet else "",
            "TESTNET_" if args.testnet else "",
        )

    # ── Paper state ────────────────────────────────────────────────────────────
    paper_state = _load_state(args.state_file, args.capital)
    initial_capital = paper_state["capital"]

    log.info(
        "Starting live paper | strategy=%s env=%s capital=%.2f leverage=%dx",
        args.strategy, environment_str, initial_capital, args.leverage,
    )

    # ── Nautilus imports ───────────────────────────────────────────────────────
    try:
        from nautilus_trader.adapters.binance.config import (
            BinanceDataClientConfig,
        )
        from nautilus_trader.adapters.binance.common.enums import (
            BinanceAccountType,
        )
        from nautilus_trader.adapters.binance.factories import (
            BinanceLiveDataClientFactory,
        )
        from nautilus_trader.live.config import TradingNodeConfig
        from nautilus_trader.live.node import TradingNode
        from nautilus_trader.model.identifiers import InstrumentId, TraderId
        from nautilus_trader.common.config import LoggingConfig
        from backend_nautilus.backtest.config import BacktestConfig
        from backend_nautilus.backtest.engine_runner import build_registry_and_actors
        from backend_nautilus.registry.adapter import RegistryAdapter
        from backend_nautilus.signals.yaml_signal_strategy import (
            YAMLSignalStrategy,
            YAMLSignalStrategyConfig,
        )
    except ImportError as exc:
        print(f"Error: cannot import Nautilus dependencies: {exc}")
        print(
            "Make sure you are running with the Nautilus venv:\n"
            "  C:/Users/ramir/Desktop/RTB-Flow-nautilus/"
            ".venv-nautilus/Scripts/python.exe scripts/run_live_nautilus.py ..."
        )
        sys.exit(1)

    # ── Binance environment enum ───────────────────────────────────────────────
    try:
        from nautilus_trader.adapters.binance.common.enums import BinanceEnvironment
        binance_env = BinanceEnvironment.TESTNET if args.testnet else BinanceEnvironment.LIVE
    except ImportError:
        # Fallback if enum path differs between Nautilus versions
        binance_env = None

    DATA_DIR = Path(args.data_dir)
    INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

    # ── Instrument provider config ─────────────────────────────────────────────
    try:
        from nautilus_trader.adapters.binance.config import BinanceInstrumentProviderConfig
        instrument_provider_config = BinanceInstrumentProviderConfig(
            load_ids=frozenset({"BTCUSDT-PERP.BINANCE"}),
        )
    except ImportError:
        instrument_provider_config = None

    # ── Build BacktestConfig for TradeSimulator ───────────────────────────────
    sim_config = BacktestConfig(
        strategy_file=strategy_path,
        strategy_name=args.strategy,
        date_from=datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        date_to=datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        mode="precise",
        initial_capital=initial_capital,
        leverage=args.leverage,
        slippage_pct=args.slippage_pct,
        taker_fee=args.fees_pct / 100.0,
        data_dir=str(DATA_DIR),
        verbose=True,
    )

    # ── Build registry and actors via engine_runner ────────────────────────────
    # engine_runner.build_registry_and_actors() uses register_base() (TestClock stubs).
    # In TradingNode, we instantiate actors directly WITHOUT calling register_base() —
    # Nautilus kernel handles registration when trader.add_actor() is called.
    # We use the registry + actor list approach: build via engine_runner for the
    # registry, then instantiate clean actor instances for the TradingNode.
    #
    # IMPORTANT: We cannot reuse actor instances from engine_runner because they
    # have TestClock/TestComponentStubs registered. We must create fresh instances.
    # The RegistryAdapter is shared across all actors (plain dict, no Nautilus deps).

    registry = RegistryAdapter()
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)

    log.info("Instantiating actors...")
    try:
        actors_all, strategy_inst = _build_actors_and_strategy(
            registry=registry,
            data_dir=DATA_DIR,
            instrument_id=INSTRUMENT_ID,
            now_ms=now_ms,
            strategies_dir=args.strategies_dir,
            sim_config=sim_config,
            verbose=args.verbose,
        )
    except Exception as exc:
        log.error("Failed to build actors/strategy: %s", exc, exc_info=True)
        sys.exit(1)

    # ── TradingNode config ─────────────────────────────────────────────────────
    data_client_kwargs: dict = {
        "account_type": BinanceAccountType.USDT_FUTURES,
        "use_agg_trade_ticks": True,
    }
    if api_key:
        data_client_kwargs["api_key"] = api_key
    if api_secret:
        data_client_kwargs["api_secret"] = api_secret
    if binance_env is not None:
        data_client_kwargs["environment"] = binance_env
    if instrument_provider_config is not None:
        data_client_kwargs["instrument_provider"] = instrument_provider_config

    data_client_config = BinanceDataClientConfig(**data_client_kwargs)

    node_config = TradingNodeConfig(
        trader_id=TraderId(f"LIVE-PAPER-001"),
        data_clients={"BINANCE": data_client_config},
        # No exec_clients — paper mode via TradeSimulator (no real orders)
        logging=LoggingConfig(log_level="INFO" if not args.verbose else "DEBUG"),
    )

    # ── Build TradingNode ──────────────────────────────────────────────────────
    log.info("Building TradingNode (env=%s)...", environment_str)
    try:
        node = TradingNode(config=node_config)
        node.add_data_client_factory("BINANCE", BinanceLiveDataClientFactory)
        node.build()
    except Exception as exc:
        log.error("TradingNode build failed: %s", exc, exc_info=True)
        sys.exit(1)

    # ── Register actors and strategy with the trader ───────────────────────────
    log.info("Registering %d actors + strategy...", len(actors_all))
    for actor in actors_all:
        node.trader.add_actor(actor)
    node.trader.add_strategy(strategy_inst)

    # ── Heartbeat ──────────────────────────────────────────────────────────────
    heartbeat: Optional[_HeartbeatThread] = None
    if args.heartbeat > 0:
        heartbeat = _HeartbeatThread(strategy_inst, registry, args.heartbeat)
        heartbeat.start()

    # ── Publisher (live snapshot for FastAPI/frontend) ─────────────────────────
    _start_ts = time.time()
    publisher = _PublisherThread(strategy_inst, registry, args, _start_ts, initial_capital)
    publisher.start()

    # ── Signal handler for graceful shutdown ───────────────────────────────────
    _shutdown_requested = threading.Event()

    def _handle_signal(signum, frame) -> None:
        log.info("Shutdown signal received (%s) — stopping TradingNode...", signum)
        _shutdown_requested.set()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    # ── Run ────────────────────────────────────────────────────────────────────
    log.info(
        "TradingNode starting — strategy=%s env=%s capital=%.2f leverage=%dx",
        args.strategy, environment_str, initial_capital, args.leverage,
    )
    log.info("Press Ctrl+C to stop.")

    try:
        # node.run() blocks until shutdown
        node.run()
    except KeyboardInterrupt:
        log.info("KeyboardInterrupt received — shutting down...")
    except Exception as exc:
        log.error("TradingNode runtime error: %s", exc, exc_info=True)
    finally:
        # ── Graceful shutdown ──────────────────────────────────────────────────
        if heartbeat is not None:
            heartbeat.stop()
        publisher.stop()

        # Save paper state
        try:
            sim = strategy_inst._sim
            final_capital = sim.capital if sim else initial_capital
            position_data = None
            pos = getattr(strategy_inst, "_current_position", None)
            if pos is not None:
                position_data = {
                    "side": str(getattr(pos, "side", "")),
                    "entry_price": float(getattr(pos, "entry_price", 0.0)),
                    "size": float(getattr(pos, "size_usdt", 0.0)),
                    "entry_time_ms": float(getattr(pos, "entry_time_ms", 0.0)),
                }
        except Exception:
            final_capital = initial_capital
            position_data = None

        _save_state(args.state_file, args.strategy, final_capital, position_data)

        log.info(
            "Shutdown complete — final capital=%.2f | trades=%d | signals=%d",
            final_capital,
            len(strategy_inst._sim.trade_history) if strategy_inst._sim else 0,
            len(strategy_inst.signals),
        )

        try:
            node.stop()
            node.dispose()
        except Exception:
            pass


# ── Actor factory (no TestClock) ───────────────────────────────────────────────

def _build_actors_and_strategy(
    registry: Any,
    data_dir: Path,
    instrument_id: Any,
    now_ms: int,
    strategies_dir: str,
    sim_config: Any,
    verbose: bool = False,
) -> tuple:
    """Instantiate all Actors and Strategy for use with TradingNode.

    Key difference from build_registry_and_actors() in engine_runner:
    - NO register_base() / TestClock / TestComponentStubs.
    - Actors are raw instances; Nautilus kernel handles base registration when
      trader.add_actor() is called, then on_start() is invoked automatically.
    - Seeds happen inside each Actor's on_start() — NOT called here.

    Returns:
        (actors_list, strategy_instance)
        actors_list: all 19 Actor instances (in order, strategy excluded)
    """
    from backend_nautilus.indicators.general.vwap_actor import VWAPActor
    from backend_nautilus.indicators.general.ohlcv_actor import OHLCVActor
    from backend_nautilus.indicators.general.bar_stats_actor import BarStatsActor
    from backend_nautilus.indicators.general.general_accumulators_actor import GeneralAccumulatorsActor
    from backend_nautilus.indicators.general.oi_tracker_actor import OITrackerActor
    from backend_nautilus.indicators.general.volume_profile_actor import VolumeProfileActor
    from backend_nautilus.indicators.general.vwap_multiperiod_actor import VwapMultiperiodActor
    from backend_nautilus.indicators.general.price_levels_actor import PriceLevelsActor
    from backend_nautilus.indicators.technical.technical_actor import TechnicalIndicatorsActor
    from backend_nautilus.indicators.orderflow.cvd_actor import CVDActor
    from backend_nautilus.indicators.orderflow.delta_actor import DeltaActor
    from backend_nautilus.indicators.orderflow.aggressive_actor import AggressiveOrderTrackerActor
    from backend_nautilus.indicators.orderflow.absorption_actor import AbsorptionActor
    from backend_nautilus.indicators.orderflow.imbalance_actor import ImbalanceActor
    from backend_nautilus.indicators.orderflow.trapped_actor import TrappedActor
    from backend_nautilus.indicators.orderflow.sweep_actor import SweepActor
    from backend_nautilus.indicators.orderflow.level_rejection_actor import LevelRejectionActor
    from backend_nautilus.indicators.orderflow.oi_signals_actor import OISignalsActor
    from backend_nautilus.indicators.orderflow.footprint_actor import FootprintActor
    from backend_nautilus.signals.yaml_signal_strategy import (
        YAMLSignalStrategy,
        YAMLSignalStrategyConfig,
    )

    log = logging.getLogger("live.builder")

    def _info(msg: str) -> None:
        if verbose:
            log.info(msg)

    _info("Instantiating VWAPActor...")
    vwap_actor = VWAPActor(
        registry=registry, data_dir=data_dir, replay_start_ms=now_ms,
    )

    _info("Instantiating OHLCVActor...")
    ohlcv_actor = OHLCVActor(registry=registry, data_dir=data_dir)

    _info("Instantiating BarStatsActor...")
    bar_stats_actor = BarStatsActor(registry=registry, data_dir=data_dir)

    _info("Instantiating GeneralAccumulatorsActor...")
    gen_accum_actor = GeneralAccumulatorsActor(registry=registry, data_dir=data_dir)

    _info("Instantiating OITrackerActor (seed-only in live — no REST polling)...")
    oi_tracker_actor = OITrackerActor(
        registry=registry, data_dir=data_dir,
        # date_from_ms=0 → seeds all available OI history (best-effort warmup)
        # In live, OI updates only come from parquet seed (no REST polling — Fase 6.1c)
        date_from_ms=0,
    )
    log.warning(
        "OITrackerActor live mode: seeded from parquet only. "
        "No live OI REST polling in Fase 6.1a — OI indicators will not update "
        "after startup. Add REST polling in Fase 6.1c."
    )

    _info("Instantiating VolumeProfileActor...")
    vol_profile_actor = VolumeProfileActor(
        registry=registry, data_dir=data_dir, replay_start_ms=now_ms,
    )

    _info("Instantiating VwapMultiperiodActor...")
    vwap_mp_actor = VwapMultiperiodActor(
        registry=registry, data_dir=data_dir, replay_start_ms=now_ms,
    )

    _info("Instantiating PriceLevelsActor...")
    price_levels_actor = PriceLevelsActor(
        registry=registry, data_dir=data_dir, replay_start_ms=now_ms,
    )

    _info("Instantiating CVDActor...")
    cvd_actor = CVDActor(registry=registry, data_dir=data_dir, strict_warmup=False)

    _info("Instantiating DeltaActor...")
    delta_actor = DeltaActor(registry=registry, data_dir=data_dir, strict_warmup=False)

    _info("Instantiating AggressiveOrderTrackerActor...")
    aggressive_actor = AggressiveOrderTrackerActor(
        registry=registry, data_dir=data_dir, strict_warmup=False,
    )

    _info("Instantiating AbsorptionActor...")
    absorption_actor = AbsorptionActor(registry=registry, data_dir=data_dir)

    _info("Instantiating ImbalanceActor...")
    imbalance_actor = ImbalanceActor(registry=registry, data_dir=data_dir)

    _info("Instantiating TrappedActor...")
    trapped_actor = TrappedActor(registry=registry, data_dir=data_dir)

    _info("Instantiating SweepActor...")
    sweep_actor = SweepActor(registry=registry, data_dir=data_dir)

    _info("Instantiating LevelRejectionActor...")
    level_rej_actor = LevelRejectionActor(
        registry=registry, data_dir=data_dir, strict_warmup=False,
    )

    _info("Instantiating OISignalsActor...")
    oi_signals_actor = OISignalsActor(
        registry=registry, data_dir=data_dir, strict_warmup=False,
    )

    _info("Instantiating FootprintActor...")
    footprint_actor = FootprintActor(
        registry=registry, data_dir=data_dir, replay_start_ms=now_ms,
    )

    _info("Instantiating TechnicalIndicatorsActor...")
    technical_actor = TechnicalIndicatorsActor(registry=registry, data_dir=data_dir)

    # ── Strategy ──────────────────────────────────────────────────────────────
    _info("Instantiating YAMLSignalStrategy (live_mode=True)...")
    strat_config = YAMLSignalStrategyConfig(
        strategies_dir=strategies_dir,
        registry=registry,
        backtest_mode="precise",   # controls active modules in RegistryBridge
        backtest_config=sim_config,
        live_mode=True,            # INFO logs, _backtest_mode=False on sub-components
    )
    strategy_inst = YAMLSignalStrategy(strat_config)

    # Actor list order matters: indicator actors FIRST, strategy registered last
    # via node.trader.add_strategy() (not in this list).
    actors_list = [
        vwap_actor,
        ohlcv_actor,
        bar_stats_actor,
        gen_accum_actor,
        oi_tracker_actor,
        vol_profile_actor,
        vwap_mp_actor,
        price_levels_actor,
        cvd_actor,
        delta_actor,
        aggressive_actor,
        absorption_actor,
        imbalance_actor,
        trapped_actor,
        sweep_actor,
        level_rej_actor,
        oi_signals_actor,
        footprint_actor,
        technical_actor,
    ]

    log.info("Built %d actors + strategy", len(actors_list))
    return actors_list, strategy_inst


if __name__ == "__main__":
    main()
