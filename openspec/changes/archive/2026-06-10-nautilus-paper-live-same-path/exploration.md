# Exploration: nautilus-paper-live-same-path (SDD-3)

> Phase: explore · Project: rtb-flow-v1.0 · Store: hybrid
> Engram: `sdd/nautilus-paper-live-same-path/explore`
> Date: 2026-06-09 · Builds on: SDD-1 (native execution trustworthy), SDD-2 (screening)

## Executive Summary

The installed `nautilus_trader` has **NO sandbox/paper execution client** — `SimulatedExchange` is a
Rust-core primitive exclusive to `BacktestEngine`, not usable inside a live `TradingNode`. Therefore
paper native fills require a **custom `PaperExecutionClient` extending `LiveExecutionClient`** that
self-generates `OrderFilled` from last-trade price + slippage, producing the SAME Nautilus event chain
as backtest. The `nautilus_trade_fill` wiring in `YAMLSignalStrategy` is already ~90% complete and has
simply never been exercised live (no exec client to route `submit_order` to). SDD-3 is primarily a
wiring + exec-client + publisher-migration problem, with record/replay/parity as a clean follow-up PR.

## Problem A — Current paper path (what must change)

`scripts/run_live_nautilus.py`: TradingNode built with only `BinanceLiveDataClientFactory`, NO exec
clients (line ~814 "No exec_clients — paper mode via TradeSimulator (no real orders)"). Strategy runs
`execution_mode="compat_fixed_slippage"` → `TradeSimulator` does all fills in-strategy. The
`_PublisherThread` (~216-532) reads `strategy._sim.capital`/`.trade_history`/`_current_position` in ~10
places and keeps its own equity + OHLC buffers (TradeSimulator has no persistent equity curve, ~221).

The seam to go native:
1. Pass `execution_mode="nautilus_trade_fill"` in `YAMLSignalStrategyConfig` (`run_live_nautilus.py:1058`).
2. Register an exec client in `TradingNodeConfig.exec_clients` so `self.submit_order()` has a venue.
3. Migrate `_PublisherThread._build_snapshot()` to read `strategy._native_ledger` / `native_trade_history`.
4. Exec client registers an account state (balance = initial_capital USDT) on connect.

## Problem B — KEY FINDING: no Nautilus sandbox exec client (verified in venv)

- No Python-accessible `SimulatedExchange` / sandbox / paper exec client in `nautilus_trader/live/`, `/execution/`, `/adapters/`.
- `SimulatedExchange` = Rust-core, `BacktestEngine`-only.
- `MockExecutionClient` (test_kit) captures calls without fills.
- **Conclusion: write a custom `PaperExecutionClient(LiveExecutionClient)`** that on `submit_order()` self-generates `OrderFilled` from last-trade price + slippage → identical event chain to backtest.

The native path in `YAMLSignalStrategy` already exists: `_submit_native_entry` (~560), `_submit_native_exit` (~615), `on_order_filled` (~692), `on_position_opened` (~752), `on_position_closed` (~771), `NativeEventLedger`. Never exercised live (no venue).

### Options for paper native fills

| Option | Description | Pros | Cons | Effort |
|---|---|---|---|---|
| **A — custom PaperExecutionClient** (recommended) | extend LiveExecutionClient; immediate OrderFilled from last price + slippage; account state on connect | true same-path; strategy wiring already done; metrics from Nautilus events; gate-comparable | implement async LiveExecutionClient lifecycle (connect/disconnect/account); ~120 lines | Medium |
| B — keep TradeSimulator, add only record/replay gate | no fill change | zero fill risk | violates same-path; fill parity unproven | Low |
| C — side BacktestEngine for fills | TradingNode for data, concurrent BacktestEngine for fills | reuses SimulatedExchange | two clocks, fragile sync | High (rejected) |

## Problem C — Record → Replay → Parity (4.1/4.2/4.3)

- **4.1 Record**: side-car recorder in `run_live_nautilus.py` buffering TradeTick → existing project parquet format (`data/btcusdt/aggTrades/YYYY-MM-DD.parquet`). Reuses the existing `DataLoader` (no Nautilus catalog needed). (Nautilus has `StreamingFeatherWriter`/`ParquetDataCatalog` but that adds a new load path — avoid.)
- **4.2 Replay**: zero new code — `run_backtest_nautilus.py --from/--to` on the recorded aggTrades, same strategy.
- **4.3 Parity gate**: pytest comparing paper signal log vs replay of recorded data — signal count, direction sequence, exit_reason distribution. Structural tolerance (mirrors SDD-1): bar-window primary; fill prices may differ ≤0.05%; exact PnL NOT required (live fill timing ≠ sim-time).

**Live-vs-sim-time fidelity nuance**: backtest sim-clock = embedded trade timestamp; live wall-clock ≠ exchange timestamp (WS jitter), but the embedded `TradeTick` timestamp drives bar aggregation identically. So **bar-granularity** signal parity is meaningful and achievable; **tick-level** timing is non-deterministic by design. The gate MUST use ±1 bar window tolerance, never strict tick equality.

## Problem D — Boundaries / non-goals

- 4.5 (`nautilus_exec_client` testnet real orders) and 4.6 (paper→live promotion doc) are LATER. Real capital stays blocked by safety/config.
- Signal/indicator logic MUST NOT change (project rule; no `if backtest_mode` in indicator code).
- `FreshnessTracker` already handles live stale detection (wired in `on_start` when live) — no change.
- OI REST poller (`_OIPollerThread`) is independent of the fill path — unchanged.

## Recommended first-slice boundary (chained PRs)

- **PR1 — 4.4 paper native fills (~250-300 lines)**: new `PaperExecutionClient` (~120); `run_live_nautilus.py` wiring + execution_mode swap + shutdown reads native_ledger (~60); `_PublisherThread` migration to native_ledger (~30); `live/config.py` slippage/fees (~15); unit tests (~80).
- **PR2 — 4.1/4.2/4.3 record/replay/parity (~200-250 lines)**: `live_recorder.py` side-car (~80); wire in run_live_nautilus.py (~20); parity gate test (~120).

Both within the 400-line budget. stacked-to-main.

## Affected / new files

- `scripts/run_live_nautilus.py` (TradingNode config, _PublisherThread, shutdown)
- `backend_nautilus/signals/yaml_signal_strategy.py` (execution_mode routing in on_start; native submit already complete)
- `backend_nautilus/live/config.py`
- NEW `backend_nautilus/live/paper_exec_client.py`
- NEW `backend_nautilus/live/live_recorder.py`
- NEW `backend_nautilus/tests/test_paper_exec_client.py`, `test_paper_parity.py`

## Risks

1. **LiveExecutionClient lifecycle** — async connect/disconnect/generate_account_state; wrong impl → silent order drops or phantom fills.
2. **_PublisherThread coupling** — reads `_sim` in ~10 places (capital, trade_history, position); migration to native_ledger has live-UI regression risk.
3. **Initial capital account registration** — PaperExecutionClient must register balance=initial_capital so `_native_entry_quantity` has a correct basis.
4. **FreshnessTracker + open position while stale** — native fills + stale stream → unknown exit state; need explicit "degrade to HOLD while position open".
5. **Parity gate bar-boundary** — last-tick-of-bar signals may shift ±1 bar (WS jitter); gate uses ±1 bar tolerance, not tick equality.

## Constraints

Fidelity inviolable; same strategy code path live↔backtest; no `if backtest_mode` in indicators; determinism in backtest/replay. strict_tdd; backend_nautilus tests use .venv-nautilus (Python 3.14).

## Next

`sdd-propose`.
