# Nautilus Backtester — Usage Guide

**Engine:** `backend_nautilus/` (NautilusTrader 1.227.0)
**CLI:** `scripts/run_backtest_nautilus.py`
**Status:** Usable for single-strategy precise-mode backtests. See limitations.

---

## Quick Start

```bash
# Run from the Nautilus venv (required — legacy venv does not have nautilus_trader)
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
    scripts/run_backtest_nautilus.py \
    --strategy 05152026_diagnostic_vwap_tap_fidelity \
    --from 2026-03-10 \
    --to 2026-03-10
```

Output is saved to `results/nautilus_<timestamp>_<strategy>/`.

---

## Prerequisites

1. **Nautilus venv** — `C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus`
   (has `nautilus_trader==1.227.0` installed).
2. **aggTrades parquet files** for the requested date range in
   `data/btcusdt/aggTrades/YYYY-MM-DD.parquet`.
3. **Historical klines** in `data/btcusdt/klines_1m/` (for actor seeding).

Check data availability:
```bash
.venv-nautilus/Scripts/python.exe scripts/run_backtest_nautilus.py --info
```

---

## CLI Arguments

| Argument | Default | Description |
|---|---|---|
| `--strategy NAME` | Required | YAML strategy name without extension |
| `--from YYYY-MM-DD` | Required | Start date (inclusive) |
| `--to YYYY-MM-DD` | Required | End date (inclusive) |
| `--mode` | `precise` | Only `precise` supported (aggTrades tick-by-tick) |
| `--capital N` | `500` | Initial capital in USDT |
| `--leverage N` | `5` | Leverage multiplier |
| `--slippage-pct N` | `0.01` | Slippage % per side |
| `--fees-pct N` | `0.055` | Taker fee % (Binance futures default) |
| `--symbol` | `btcusdt` | Symbol in lowercase |
| `--data-dir PATH` | `data/` | Historical data root directory |
| `--strategies-dir PATH` | `backend/signals/strategies/` | YAML strategies directory |
| `--output DIR` | `results/nautilus_<ts>_<strat>/` | Output directory |
| `--verbose` / `-v` | Off | Enable detailed logging and progress |
| `--info` | Off | Show available data and exit |

---

## Output Files

After a run, the output directory contains:

| File | Description |
|---|---|
| `trades.json` | All simulated trades as JSON array (entry/exit time, price, PnL, exit reason, etc.) |
| `metrics.json` | Full metrics dict (win rate, profit factor, max drawdown, Sharpe, by exit reason, by market mode, ...) |
| `equity.json` | Equity curve points (trade-by-trade: equity, peak, drawdown_pct) |
| `report.txt` | Human-readable summary report |

### trades.json schema

```json
{
  "id": 1,
  "strategy_name": "05152026_diagnostic_vwap_tap_fidelity",
  "direction": "LONG",
  "entry_time": 1773148200000,
  "entry_price": 83512.34,
  "exit_time": 1773149700000,
  "exit_price": 83645.21,
  "exit_reason": "take_profit_2",
  "pnl_gross": 12.45,
  "pnl_net": 10.32,
  "pnl_pct": 2.06,
  "duration_seconds": 1500,
  "max_favorable": 14.8,
  "max_adverse": -2.1,
  "convergence_score": 3,
  "market_mode": "TRENDING_BULLISH",
  "position_size_usdt": 500.0,
  "leverage": 5,
  "is_partial": false
}
```

---

## Differences vs Legacy Backtester (`scripts/run_backtest.py`)

| Feature | Legacy (`run_backtest.py`) | Nautilus (`run_backtest_nautilus.py`) |
|---|---|---|
| Engine | Python pure — `backend/` | NautilusTrader Rust+Python — `backend_nautilus/` |
| Mode: fast | Yes (klines 1m) | Not supported (Fase 5) |
| Mode: precise | Yes (aggTrades) | Yes — only supported mode |
| Mode: full | Yes (aggTrades + depth) | Not supported (Fase 5) |
| Multi-strategy | Yes (`--strategy all`) | No — single-strategy only (known debt) |
| Matching engine | Fixed slippage % | Fixed slippage % (real LOB matching in Fase 3c, deferred) |
| Determinism | Convention-based | Architecture-based (Rust core, single-threaded) |
| Fidelity backtest↔live | Verified, convention | Identical engine in both modes |
| Database persistence | Yes (SQLite) | No (JSON files only) |
| Indicator cache | Yes (`--build-cache-dir`) | Not implemented |
| Módulo 3.3 (technical) | No | Yes — ATR, RSI, BB, EMA, SMA, WMA, MACD, Stoch, Donchian, Keltner, ROC, DMI in 5 TFs (115 keys) |

### When to use which

- **Hunting edge on many strategies** → use legacy backtester + indicator cache
  (`scripts/build_cache_incremental.py`). Much faster for batch evaluation.
- **Validating a specific strategy with maximum fidelity** → use Nautilus backtester.
  Same engine as future live execution, zero wall-clock risk.
- **Debugging signal/trade parity** → use Nautilus backtester with `--verbose`.

---

## Multi-day Runs

The CLI handles multi-day ranges by iterating day by day. Capital rolls over
from one day to the next. Each day re-seeds the indicator actors independently
(same behavior as the legacy `precise` mode).

```bash
# One week
.venv-nautilus/Scripts/python.exe scripts/run_backtest_nautilus.py \
    --strategy 05152026_diagnostic_vwap_tap_fidelity \
    --from 2026-03-10 \
    --to 2026-03-16 \
    --capital 1000 --leverage 5 --verbose
```

Known behavior: the first ~4H of each day (after midnight UTC) has partial
warm-up for some seeded indicators. This is consistent with legacy `precise`
mode.

---

## Troubleshooting

### `ImportError: No module named 'nautilus_trader'`

You are using the wrong Python. Run with:
```
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe ...
```

### `Error: strategy 'X' not found`

Check the strategies directory:
```bash
.venv-nautilus/Scripts/python.exe scripts/run_backtest_nautilus.py \
    --strategy __list__ --from 2026-01-01 --to 2026-01-01
# Will error and print available strategies
```

Or list directly:
```
ls backend/signals/strategies/
```

### `Warning: N day(s) missing aggTrades`

Download the missing data:
```bash
python scripts/download_history.py --from 2026-03-01 --to 2026-03-31 --mode precise
```

### Seed warnings during startup

Messages like `VolumeProfileActor seed WARN: ...` are expected when the actor
cannot find historical klines for a given date range. The actor falls back to
graceful defaults. The backtest continues.

### Strategy has 0 trades

Possible causes:
1. The strategy's conditions never triggered in that date range.
2. The strategy's indicators (vpoc_4h, vwap_weekly, etc.) are trade-only in
   legacy mode. In Nautilus precise mode, vpoc/vah/val ARE seeded — but
   vwap_weekly/monthly are not (require REST seed, deferred).
3. The strategy YAML has `enabled: false`.

Run with `--verbose` to see the evaluation log.

---

## Examples

### Diagnostic strategy (fidelity-validated)

```bash
.venv-nautilus/Scripts/python.exe scripts/run_backtest_nautilus.py \
    --strategy 05152026_diagnostic_vwap_tap_fidelity \
    --from 2026-03-10 --to 2026-03-10
```

### VAH position gate strategy

```bash
.venv-nautilus/Scripts/python.exe scripts/run_backtest_nautilus.py \
    --strategy 05142026_test_generator_manual_vah_position_only \
    --from 2026-03-10 --to 2026-03-15 \
    --capital 1000 --leverage 10 --verbose
```

### Momentum long (longer range)

```bash
.venv-nautilus/Scripts/python.exe scripts/run_backtest_nautilus.py \
    --strategy momentum_long \
    --from 2026-02-01 --to 2026-03-31 \
    --capital 500 --leverage 5
```

---

## Internal Architecture

The CLI is backed by three modules:

| Module | Role |
|---|---|
| `backend_nautilus/backtest/engine_runner.py` | Shared wireup: builds 18 Actors + YAMLSignalStrategy, runs replay loop |
| `backend_nautilus/backtest/config.py` | BacktestConfig dataclass (fees, leverage, slippage, etc.) |
| `backend_nautilus/backtest/metrics.py` | BacktestMetrics.calculate() — same as legacy |
| `backend_nautilus/backtest/simulator.py` | TradeSimulator — tracks positions, PnL, equity curve |
| `backend_nautilus/signals/yaml_signal_strategy.py` | YAML strategy interpreter (Actors + exits) |

The `engine_runner` module is the canonical wire-up. The A/B test harnesses in
`backend_nautilus/tests/_ab_capture_new.py` and `test_trade_parity.py` also use
this module to avoid duplication.
