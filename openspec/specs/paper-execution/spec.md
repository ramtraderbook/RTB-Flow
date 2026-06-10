# Paper-Execution Specification

> Capability: paper-execution — PaperExecutionClient + live wiring producing native Nautilus fills in paper trading mode.
> 
> Change: nautilus-paper-live-same-path · Scope: PR1 (WU 4.4)
> 
> Source: `openspec/changes/nautilus-paper-live-same-path/specs/paper-execution/spec.md` (merged 2026-06-10)

## Purpose

Define what MUST be true after PR1 lands: paper trading routes orders through a live execution client (SandboxExecutionClient, Option A'), producing the SAME Nautilus event chain (`OrderFilled` → `PositionOpened` / `PositionClosed`) as the backtest `SimulatedExchange`. `TradeSimulator` must NOT be invoked in the paper path.

---

## REQUIREMENTS

### Requirement: Paper Fills Come From Execution Client, Not TradeSimulator

When `run_live_nautilus.py` is started in paper mode, ALL order fills MUST be produced by a native execution client (e.g. `SandboxExecutionClient`). No `TradeSimulator` method (`_sim.fill_order`, `_sim.process_trade`, etc.) MUST be called in the execution path. Fill events are `OrderFilled`, `PositionOpened`, and `PositionClosed` emitted through the Nautilus message-bus — identical event types as the backtest native chain.

#### Scenario: Entry order produces OrderFilled at market price

- GIVEN a paper run with `execution_mode="nautilus_trade_fill"` configured
- WHEN the strategy emits a LONG entry signal and `submit_order()` is called
- THEN the execution client receives the order and emits an `OrderFilled` event
- AND the fill price equals the last trade price (market fill, no synthetic slippage in A′)
- AND no `TradeSimulator` method is invoked during this fill

#### Scenario: Exit order (full close) produces PositionClosed with realized PnL

- GIVEN an open long position entered via a native fill
- WHEN the strategy submits a full-size exit order (SELL, reduce_only=False or full quantity)
- THEN the execution client emits `OrderFilled` then `PositionClosed`
- AND `PositionClosed.realized_pnl` is non-zero and reflects the price difference between entry fill price and exit fill price, net of configured fees
- AND `TradeSimulator` is not involved

#### Scenario: Partial exit (reduce_only) produces OrderFilled without PositionClosed

- GIVEN an open long position with quantity Q
- WHEN the strategy submits a partial exit order for quantity q < Q
- THEN the execution client emits `OrderFilled` for quantity q
- AND `PositionClosed` is NOT emitted (position remains open with quantity Q − q)
- AND the ledger reflects the remaining open quantity

---

### Requirement: Initial Account State Registered on Connect

The execution client's `connect()` method (or `generate_account_state()`) MUST register an account state with `balance = initial_capital USDT` before any order is submitted. `_native_entry_quantity()` sizes the first trade from that balance. Equity rolls forward after each `PositionClosed` event exactly as in backtest (cumulative realized PnL added to initial_capital).

#### Scenario: First entry is sized from initial_capital

- GIVEN a fresh paper run with `initial_capital = 10 000 USDT` and no prior trades
- WHEN the execution client connects and the first entry signal fires
- THEN the registered account balance is `10 000 USDT`
- AND `_native_entry_quantity()` computes quantity from that balance (same formula as backtest: `initial_capital * position_pct * leverage / entry_price`)

#### Scenario: Second entry is sized from updated equity after a winning trade

- GIVEN a paper run where trade 1 closes with `realized_pnl = +300 USDT`
- WHEN `on_position_closed` is processed and trade 2's entry signal fires
- THEN `_native_current_equity` equals `10 300 USDT`
- AND trade 2 position size is strictly greater than trade 1's at the same `position_pct`, `leverage`, and `entry_price`

#### Scenario: Equity shrinks after a losing trade

- GIVEN a paper run where trade 1 closes with `realized_pnl = -200 USDT`
- WHEN the next entry signal fires
- THEN `_native_current_equity` equals `9 800 USDT`
- AND position size is strictly smaller than at initial capital

---

### Requirement: _PublisherThread Reads Native Ledger — No _sim Reads in Paper Path

`_PublisherThread._build_snapshot()` MUST source ALL of the following fields from the native ledger and `native_trade_history`, not from `_sim` attributes:

| Snapshot field      | Source                                              |
|---------------------|-----------------------------------------------------|
| `capital`           | `strategy._native_current_equity`                   |
| `trade_history`     | `strategy._native_trade_history`                    |
| `position`          | `strategy._native_ledger` current position          |
| `equity`            | same as `capital` (rolling native equity)           |

No `strategy._sim.*` reference MUST remain active in the paper-mode snapshot path.

#### Scenario: Monitoring snapshot reflects a native fill

- GIVEN a paper run where a native fill has just closed trade 1 with +300 USDT PnL
- WHEN `_PublisherThread._build_snapshot()` is called
- THEN the returned snapshot's `capital`/`equity` equals `initial_capital + 300`
- AND `trade_history` contains exactly 1 entry sourced from `_native_trade_history`
- AND `position` is `None` / flat (position closed)
- AND no `_sim` attribute was accessed to build this snapshot

---

### Requirement: Slippage and Fees Are Configurable via live/config.py

**NOTE (A' Design Decision):** This capability uses `SandboxExecutionClient` which fills at market price (0 bps slippage). The `paper_slippage_bps` parameter below is exposed for configuration but defaults to 0.0 (market fills = same as backtest native path). Custom implementations (Option A fallback) may apply this parameter; A' does not.

`backend_nautilus/live/config.py` MUST expose two numeric parameters for future use:

- `paper_slippage_bps` (float, default 0.0) — one-way adverse slippage in basis points applied by custom fill implementations; A' (SandboxExecutionClient) ignores this and fills at market.
- `paper_fee_rate` (float, default 0.0005 = 0.05%) — taker fee rate applied to notional value on each fill; reduces realized PnL.

Both parameters MUST be documented with units in the config file.

#### Scenario: Fees reduce realized PnL on close

- GIVEN `paper_fee_rate = 0.0005`, entry fill at `100 000`, exit fill at `101 000`, quantity `0.1 BTC`
- WHEN `PositionClosed` is emitted
- THEN `realized_pnl` equals gross PnL (`100`) minus fees on both legs (`100 000 * 0.1 * 0.0005 + 101 000 * 0.1 * 0.0005 = 10.05`) i.e. `realized_pnl ≈ 89.95 USDT` (tolerance ±0.01)

#### Scenario: Zero fees produce fill at market, full gross PnL

- GIVEN `paper_fee_rate = 0.0`, entry fill at `100 000`, exit fill at `101 000`, qty `0.1`
- WHEN fills occur and position closes
- THEN `realized_pnl = 100.0 USDT`

---

### Requirement: Stale-While-Open Behavior Is HOLD — No Auto-Flatten

When `FreshnessTracker` reports the data stream as stale AND a native position is currently open, the strategy MUST:

1. Emit NO new entry or exit signals (return HOLD / no `submit_order()` calls).
2. NOT auto-close or auto-flatten the open position.

When the stream recovers (freshness restored), exit evaluation resumes normally on the next indicator publish cycle. This behavior is IDENTICAL whether or not the execution client is active; it is a strategy-level policy, not exec-client logic.

#### Scenario: Stale stream with open position — no new orders

- GIVEN a paper run with an open long position of 0.05 BTC
- WHEN `FreshnessTracker` transitions to stale (stream timeout exceeded)
- THEN the strategy emits no new signals on the next evaluation cycle
- AND no `submit_order()` call is made
- AND the position remains open at 0.05 BTC
- AND the execution client receives no new order submissions during the stale window

#### Scenario: Stream recovers — exit evaluation resumes

- GIVEN a paper run that was stale with an open long position
- WHEN the data stream recovers and `FreshnessTracker` returns to fresh
- THEN the strategy's exit conditions are evaluated normally on the next cycle
- AND if exit conditions are met, `submit_order()` is called and the position fills via the execution client
- AND no position was auto-closed during the stale window

---

### Requirement: No Signal or Indicator Output Change; No Wall-Clock Leak in Decision Path

The addition of a paper execution client MUST NOT change signal or indicator outputs for the same input stream. The decision pipeline (indicator calculators, signal engine, `YAMLSignalStrategy.on_data()` branches) MUST remain free of `time.time()`, `time.monotonic()`, and `datetime.now()` calls.

The execution client MAY stamp `OrderFilled` events with live wall-clock time (correct for a live execution client); this is limited to the fill-event timestamp and MUST NOT propagate into indicator computation, throttle gates, or signal output.

#### Scenario: Indicator output is unchanged for identical input stream

- GIVEN a paper run receiving the same aggTrades sequence as a reference backtest run (same strategy, same config, `nautilus_trade_fill` mode in both)
- WHEN the paper run's indicator registry snapshots are compared to the backtest reference snapshots at matched sim-time boundaries
- THEN all indicator values are identical (within floating-point equivalence)
- AND no divergence is attributable to a wall-clock read in the decision path

#### Scenario: No wall-clock call exists in the indicator or signal path

- GIVEN a static analysis or unit test scanning the indicator and signal modules
- WHEN `time.time()`, `time.monotonic()`, `datetime.now()` are searched in `backend_nautilus/indicators/`, `backend_nautilus/signals/`, and the strategy's `on_data()` / `on_bar()` handlers (excluding the execution client itself)
- THEN no such call is found in any code path that influences indicator values, throttle resets, or signal decisions

---

### Requirement: End-to-End Smoke Run Passes With Mocked TradeTick Data

A smoke test MUST drive a full entry → fill → exit → `PositionClosed` lifecycle through the execution client using MOCKED `TradeTick` data — no live network connection required. The test MUST run under `.venv-nautilus` (Python 3.14) and MUST NOT be collected by the default `pytest` invocation (which uses the standard venv). The smoke test is the primary acceptance gate for the PR1 integration.

#### Scenario: Mocked TradeTick drives full native fill lifecycle

- GIVEN an execution client instance wired to a strategy with a minimal YAML (one entry condition, one exit condition)
- AND a sequence of synthetic `TradeTick` objects injected without a live WS connection
- WHEN ticks sufficient to trigger entry then exit are fed through the strategy
- THEN `OrderFilled` (entry) is emitted by the execution client
- AND `PositionOpened` fires and `_native_ledger` records the open position
- AND `OrderFilled` (exit) is emitted
- AND `PositionClosed` fires with a non-None `realized_pnl`
- AND the test completes without raising any exception

#### Scenario: Smoke run does not require live Binance WebSocket

- GIVEN the smoke test environment with no network access
- WHEN the smoke test is executed under `.venv-nautilus`
- THEN the test completes successfully (no connection refused, no timeout)
- AND all fills are self-generated by the execution client from injected tick data

---

## Hard Constraints (Non-Negotiable)

1. **Fidelity inviolable**: the strategy code path for `nautilus_trade_fill` mode MUST be identical between paper (live `TradingNode`) and backtest (`BacktestEngine`). No `if paper_mode:` branches in strategy or indicator code.

2. **No wall-clock in decision path**: `time.time()`, `time.monotonic()`, and `datetime.now()` are forbidden in any code path that influences indicator values, throttle gates, bar resets, or signal output. Allowed only inside the execution client for fill-event timestamps.

3. **Tests require nautilus venv**: tests in `backend_nautilus/tests/` MUST be invoked via `.venv-nautilus` (Python 3.14). The default `pytest` invocation collects 0 tests from `backend_nautilus/tests/` — this is expected and correct.

---

## Non-Goals (out of PR1 scope)

- Record → replay → parity gate (PR2, WU 4.1/4.2/4.3).
- Real/testnet execution client (WU 4.5).
- Real capital deployment (blocked by safety/config).
- Removing `TradeSimulator` from the codebase (kept for rollback).
- Changes to signal/indicator logic or YAML strategy schema.
