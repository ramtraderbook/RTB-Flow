# Nautilus Backtester — Usage Guide

**Engine:** `backend_nautilus/` (NautilusTrader 1.227.0)
**CLI:** `scripts/run_backtest_nautilus.py`
**Frontend:** `/nautilus` panel in the web UI (Fase 4a)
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

## Result Classification

Every `metrics.json` produced by a Nautilus backtest run carries metadata that classifies the result:

### Result classes

| Class | Meaning | When |
|---|---|---|
| `VALIDATED` | Edge-confidence grade. Fresh replay through Nautilus event ledger. | `nautilus_trade_fill` + gates passed, or `compat_fixed_slippage` fresh baseline |
| `SCREENING` | Cache-screened candidate. Use for filtering, not final edge proof. | Any cache path used (`nautilus_native` or `legacy_indicator_bridge`) |
| `EXPERIMENTAL` | Native execution without gate confirmation. | `nautilus_trade_fill` with gates untested |
| `BLOCKED` | Result prevented by gate failure or unsupported mode. | Gates `failed` or `nautilus_l2_fill` attempted |

### Additional metadata fields in `metrics.json`

| Field | Description |
|---|---|
| `result_class` | One of the four classes above |
| `gate_status` | `passed`, `failed`, or `untested` |
| `gate_metadata` | Full gate summary dict (env metadata, failed/untested gate names, warnings) |
| `cache_source` | `"none"`, `"nautilus_native"`, or `"legacy_indicator_bridge"` |

### Gate summary environment metadata

The fidelity gate summary (`fidelity_gates_summary.json`) now includes:

- `python_executable` — which Python ran the gates
- `python_version` — Python version string
- `nautilus_trader_available` — `true`/`false`
- `nautilus_trader_version` — e.g., `"1.227.0"` (if available)
- `generated_at_utc` — ISO 8601 timestamp
- `cwd` — working directory at gate run time

**Wrong-environment protection:** If the gate summary was produced by a Python without `nautilus_trader`, the backtest CLI treats it as `untested` (with a warning) instead of `failed`. This prevents a wrong-Python gate run from blocking native execution.

### Cache sources

| Source | Description |
|---|---|
| `none` | No cache used; full fresh replay with live actor computation |
| `nautilus_native` | Nautilus-native indicator snapshot cache (`scripts/build_cache_nautilus.py`) |
| `legacy_indicator_bridge` | Legacy indicator cache bridged into Nautilus (`scripts/build_cache_incremental.py`) |

Cache results are always `SCREENING`. Never trust cache results as final edge proof — validate candidates with fresh Nautilus replay.

---

## Benchmark Commands

These commands provide reproducible baselines for verifying the backtester pipeline.

### Fidelity gates

```bash
# Run all fidelity gates from the Nautilus venv
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
    scripts/run_fidelity_gates.py
```

Output written to project-root `fidelity_gates_summary.json`. Expected: `GATE_PASS all` with `nautilus_trader_available=true`.

### Bounded compat fresh replay (screening/validation)

```bash
# Smoke test: compat_fixed_slippage with max tick limit
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
    scripts/run_backtest_nautilus.py \
    --strategy 05152026_diagnostic_vwap_tap_fidelity \
    --from 2026-03-10 --to 2026-03-10 \
    --max-ticks 10000
```

Expected: exit 0, `result_class=VALIDATED`, `cache_source=none`, 1+ trades.

### Bounded native fresh replay

```bash
# Smoke test: nautilus_trade_fill with max tick limit
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
    scripts/run_backtest_nautilus.py \
    --strategy 05152026_diagnostic_vwap_tap_fidelity \
    --from 2026-03-10 --to 2026-03-10 \
    --execution-mode nautilus_trade_fill --force-native \
    --max-ticks 10000
```

Expected: exit 0, `result_class=VALIDATED`, `cache_source=none`, `native_fills_count` >= 1.

### Cache build (screening infrastructure)

```bash
# Build Nautilus-native cache for a date range (idempotent, chunked)
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
    scripts/build_cache_nautilus.py \
    --from 2026-03-01 --to 2026-03-31 \
    --chunk-days 30 --warmup-days 14
```

Cache results are `SCREENING` only. All candidate strategies must be validated with fresh Nautilus replay before claiming edge.

### Notes

- All benchmark commands use the Nautilus venv Python explicitly.
- Do **not** run a build after benchmarking. Benchmarks verify existing code, not build artifacts.
- The `--max-ticks` flag in smoke tests bounds runtime to ~15-30s per command.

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
| Indicator cache | Yes (`--build-cache-dir`) | Yes (`scripts/build_cache_nautilus.py`, screening only) |
| Módulo 3.3 (technical) | No | Yes — ATR, RSI, BB, EMA, SMA, WMA, MACD, Stoch, Donchian, Keltner, ROC, DMI in 5 TFs (115 keys) |

### When to use which

- **Hunting edge on many strategies** → use legacy backtester + indicator cache
  (`scripts/build_cache_incremental.py`) or Nautilus cache (`scripts/build_cache_nautilus.py`) for bounded screening.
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

### Cache invalidation and safe use (PR4)

`backend_nautilus/backtest/cache.py` is the **canonical cache implementation** for PR4.

- Cache key schema is strict:
  `date + symbol + code_hash + actor_plan_hash + execution_mode`.
- If any key component changes, cache entry is treated as stale and ignored.
- On stale detection, loader logs a warning and forces fresh replay.

`backend_nautilus/backtest/nautilus_cache.py` remains as compatibility/experimental path.
It is not the canonical policy source for invalidation rules.

Safe-use rules:

1. Use cache only for **screening results — not verified execution**.
2. Any candidate strategy MUST be re-run with full Nautilus backtest (orders/fills path) before claiming edge.
3. Rebuild cache when:
   - indicator actor code changes (`code_hash` drift),
   - actor composition/planner changes (`actor_plan_hash` drift),
   - execution mode changes.
4. Incremental builds are idempotent: existing valid day-keys are skipped, missing keys are built.

Parity scope note (current PR4 status):

- `backend_nautilus/tests/test_cache_parity.py` includes:
  - strict cache-layer parity checks at `1e-10` for snapshot replay wiring, and
  - a full 3-day end-to-end gate (`2026-03-10` → `2026-03-12`) that builds Nautilus
    cache snapshots and asserts cache-vs-fresh replay parity for signals/trades at
    `1e-10` tolerance in compat execution mode.
- Runtime expectation: the full 3-day gate is intentionally heavy. Recent local runs took
  approximately **30-45 minutes** (`1 passed in 2725.76s`; full cache suite `6 passed in
  1812.14s`). Do not place this gate in a fast pre-commit loop; use it as a fidelity gate
  before promoting cache changes.

### Catalog conversion stability (PR4)

`scripts/convert_aggTrades_to_catalog.py` now writes JSON markers per day with source parquet signature
(`size` + `mtime_ns`, plus day/symbol/schema). A day is skipped only when marker matches current source signature.
If source parquet changes, conversion re-runs automatically for that day.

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

---

## Using from the Frontend (Fase 4a)

The backend registers a FastAPI router at `/api/nautilus/backtest/*` so the
existing frontend can launch and monitor runs without touching the terminal.

### How it works

1. The backend (`backend/main.py`) imports `backend_nautilus.api.backtest_routes`
   and registers it via `app.include_router(nautilus_backtest_router)` — this is
   the only modification to `backend/` for Fase 4a.
2. The router spawns `scripts/run_backtest_nautilus.py` as a subprocess using the
   Nautilus venv Python (auto-detected from a fixed path), so the Nautilus import
   chain (nautilus_trader C extensions) never runs inside the FastAPI event loop.
3. Output files are written to `results/nautilus_<run_id>_<strategy>/`.
4. The frontend polls `GET /api/nautilus/backtest/runs/{run_id}/status` every 2s
   and fetches the result once status is `done`.

### Frontend flow

1. Navigate to `/nautilus` in the web UI (NAUTILUS link in the header nav).
2. Select a strategy from the dropdown (loaded from `GET /strategies`).
3. Pick a date range, adjust capital/leverage/fees as needed.
4. Click **RUN BACKTEST**.
5. Progress bar and log tail update every 2 seconds while the run is active.
6. When done: metrics table (PnL, win rate, Sharpe, etc.) and equity curve appear.
7. Full trades/report are available at `GET /runs/{run_id}/result`.

### API endpoints

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/nautilus/backtest/run` | Launch a run |
| GET | `/api/nautilus/backtest/runs/{id}/status` | Poll status + log tail |
| GET | `/api/nautilus/backtest/runs/{id}/result` | Full result (trades, metrics, equity) |
| GET | `/api/nautilus/backtest/runs` | List all runs |
| DELETE | `/api/nautilus/backtest/runs/{id}` | Cancel + remove from store |
| GET | `/api/nautilus/backtest/strategies` | List available strategies |

### backend/main.py modification note

This is a deliberate exception to the "don't modify backend/" rule. The router
registration is wrapped in a try/except so if `backend_nautilus` is not importable
(e.g., wrong Python env), the main backend starts normally without the Nautilus
endpoints. See `docs/MIGRACION_NAUTILUS.md` for the rationale.

### Tests

```bash
pytest backend_nautilus/tests/test_api_backtest.py -v
```

11 smoke tests covering routing, validation (bad dates, bad strategy, no data),
status/result/delete on missing runs, and subprocess launch with mocked Popen.
