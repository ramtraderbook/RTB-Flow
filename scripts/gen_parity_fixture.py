#!/usr/bin/env python3
"""Generate synthetic fixture for paper-replay parity test (SDD-3 PR2).

Run once under .venv-nautilus to produce:
  backend_nautilus/tests/fixtures/live_capture/btcusdt/aggTrades/2026-06-10.parquet
  backend_nautilus/tests/fixtures/strategies/parity_test.yaml
  backend_nautilus/tests/fixtures/expected_trades.json

This script is run once during T4 authoring; it is NOT part of CI.
The produced fixture files ARE committed; this generator is not required after that.

Usage:
    C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \\
        scripts/gen_parity_fixture.py
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(_SCRIPT_DIR)
NAUTILUS_ROOT = "C:/Users/ramir/Desktop/RTB-Flow-nautilus"
for _p in [NAUTILUS_ROOT, PROJECT_ROOT]:
    if _p in sys.path:
        sys.path.remove(_p)
sys.path.insert(0, NAUTILUS_ROOT)
sys.path.insert(0, PROJECT_ROOT)

import pandas as pd

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

FIXTURE_ROOT = Path(PROJECT_ROOT) / "backend_nautilus" / "tests" / "fixtures"
LIVE_CAPTURE_DIR = FIXTURE_ROOT / "live_capture" / "btcusdt" / "aggTrades"
STRATEGIES_DIR = FIXTURE_ROOT / "strategies"
PARQUET_PATH = LIVE_CAPTURE_DIR / "2026-06-10.parquet"
YAML_PATH = STRATEGIES_DIR / "parity_test.yaml"
EXPECTED_PATH = FIXTURE_ROOT / "expected_trades.json"

LIVE_CAPTURE_DIR.mkdir(parents=True, exist_ok=True)
STRATEGIES_DIR.mkdir(parents=True, exist_ok=True)

# ---------------------------------------------------------------------------
# Step 1 — Synthetic parquet: 200 ticks across 4 complete 5m bars (08:00-08:20 UTC)
#
# 2026-06-10 08:00:00 UTC = 1_781_078_400_000 ms
# Bar 0: [08:00, 08:05) = [0, 300_000) ms offset → 50 ticks at 6s intervals
# Bar 1: [08:05, 08:10)                         → 50 ticks
# Bar 2: [08:10, 08:15)                         → 50 ticks
# Bar 3: [08:15, 08:20)                         → 50 ticks (last one at 08:19:54)
# ---------------------------------------------------------------------------

BASE_MS = 1_781_078_400_000  # 2026-06-10 08:00:00 UTC
TICKS_PER_BAR = 50
TICK_INTERVAL_MS = 6_000     # 6 seconds
N_BARS = 4
TOTAL_TICKS = TICKS_PER_BAR * N_BARS

rows = []
for bar_idx in range(N_BARS):
    bar_start_ms = BASE_MS + bar_idx * 300_000
    for tick_idx in range(TICKS_PER_BAR):
        ts_ms = bar_start_ms + tick_idx * TICK_INTERVAL_MS
        # Price trends gently up across bars, flat within each bar
        price = 50_000.0 + bar_idx * 50.0 + tick_idx * 0.5
        qty = 0.01 + (tick_idx % 10) * 0.005  # variety in qty
        # Alternate aggressor: even ticks are BUYER, odd are SELLER
        is_buyer_maker = (tick_idx % 2 == 0)
        rows.append({
            "timestamp": ts_ms,
            "price": price,
            "quantity": qty,
            "is_buyer_maker": is_buyer_maker,
        })

df = pd.DataFrame(rows, columns=["timestamp", "price", "quantity", "is_buyer_maker"])
df = df.astype({
    "timestamp": "int64",
    "price": "float64",
    "quantity": "float64",
    "is_buyer_maker": "bool",
})
df.sort_values("timestamp", inplace=True)
df.reset_index(drop=True, inplace=True)
df.to_parquet(PARQUET_PATH, compression="snappy", index=False)
print(f"[gen] Wrote {len(df)} ticks to {PARQUET_PATH}")
print(f"[gen] Price range: {df['price'].min():.1f} – {df['price'].max():.1f}")
print(f"[gen] Ts range: {df['timestamp'].iloc[0]} – {df['timestamp'].iloc[-1]}")

# ---------------------------------------------------------------------------
# Step 2 — Strategy YAML: minimal condition (ohlcv_close > 1.0 — always true)
# ---------------------------------------------------------------------------

YAML_CONTENT = """name: "parity_test"
version: "1.0"
description: "Minimal parity gate strategy — fires on every 5m bar close. NOT for production."
direction: "LONG"
enabled: true
primary_timeframe: "5m"
cooldown_seconds: 0
max_daily_trades: 50

allowed_market_modes:
  - RANGE
  - TRENDING_BULLISH
  - TRENDING_BEARISH
  - TRANSITION

required_conditions:
  - module: "general"
    indicator: "ohlcv_close"
    operator: ">"
    value: 1.0
    description: "ohlcv_close > 1.0 — always true for any real BTC price"

optional_conditions:
  min_required: 0
  conditions: []

exit_conditions: []

stop_loss:
  type: "none"

take_profit:
  type: "none"

position_size:
  sizing_mode: "fixed_usd"
  fixed_usd_amount: 100.0

exit_config:
  trailing:
    enabled: false
  tp1_close_pct: 100
  context_invalidation: false
  max_hold_seconds: 300
  exit_on_exhaustion: false

tags:
  - test
  - parity
"""

YAML_PATH.write_text(YAML_CONTENT, encoding="utf-8")
print(f"[gen] Wrote strategy YAML to {YAML_PATH}")

# ---------------------------------------------------------------------------
# Step 3 — Run replay harness and capture trades
# ---------------------------------------------------------------------------

print("[gen] Running replay harness on fixture data...")

from nautilus_trader.model.identifiers import InstrumentId
from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.engine_runner import (
    build_registry_and_actors,
    build_strategy,
    run_replay_loop,
)
from backend_nautilus.backtest.data_loader import DataLoader

INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
DATA_DIR = FIXTURE_ROOT / "live_capture"

# Load fixture trades
loader = DataLoader(data_dir=str(DATA_DIR))
df_trades = loader.load_agg_trades("2026-06-10", "2026-06-10")
print(f"[gen] Loaded {len(df_trades)} trades from fixture")

# Build actors
replay_start_ms = int(df_trades["timestamp"].iloc[0])
registry, actors_with_bar, actors_tick = build_registry_and_actors(
    data_dir=DATA_DIR,
    replay_start_ms=replay_start_ms,
    instrument_id=INSTRUMENT_ID,
    trader_id="GEN-001",
    verbose=False,
)

# Build strategy
config = BacktestConfig(
    strategy_file=str(YAML_PATH),
    strategy_name="parity_test",
    date_from="2026-06-10",
    date_to="2026-06-10",
    mode="precise",
    initial_capital=500.0,
    leverage=5,
)
strategy = build_strategy(
    registry=registry,
    instrument_id=INSTRUMENT_ID,
    strategies_dir=str(STRATEGIES_DIR),
    backtest_config=config,
    actors_with_bar=actors_with_bar,
    actors_tick=actors_tick,
)

# Run replay
result = run_replay_loop(
    df_trades=df_trades,
    actors_with_bar=actors_with_bar,
    actors_tick=actors_tick,
    instrument_id=INSTRUMENT_ID,
    strategy=strategy,
    verbose=False,
)

trades = result.trade_history
print(f"[gen] Replay complete — {len(trades)} trades produced")

if not trades:
    print("[gen] ERROR: no trades produced — check strategy conditions and fixture data")
    sys.exit(1)

for i, t in enumerate(trades):
    print(f"  trade[{i}]: direction={t.get('direction')} entry_time={t.get('entry_time')} exit_reason={t.get('exit_reason')}")

# ---------------------------------------------------------------------------
# Step 4 — Freeze expected_trades.json
# ---------------------------------------------------------------------------

# The parity gate uses entry_time (ms from to_dict()), direction, exit_reason.
# Store exactly what to_dict() returns — the parity test will compare against this.
EXPECTED_PATH.write_text(
    json.dumps(trades, indent=2, default=str),
    encoding="utf-8",
)
print(f"[gen] Froze {len(trades)} trades to {EXPECTED_PATH}")
print("[gen] Fixture generation complete.")
