# Execution Specification

## Purpose

Nautilus-native order path for `YAMLSignalStrategy`: signals produce Nautilus orders, fills/PnL/trades come from Nautilus events, not `TradeSimulator`. Compatibility mode preserved as regression bridge.

## Requirements

### Requirement: Execution Mode Configuration

The system SHALL expose an `execution_mode` config with three values: `compat_fixed_slippage`, `nautilus_trade_fill`, `nautilus_l2_fill`. Default MUST be `nautilus_trade_fill`. The `--allow-native-experimental` CLI flag and the `allow_native_experimental` API field MUST be removed entirely. `compat_fixed_slippage` MUST remain available as an explicit `--execution-mode` choice for baseline comparison and rollback. `nautilus_l2_fill` MUST remain hard-rejected regardless of gate state.

#### Scenario: Default mode is nautilus_trade_fill

- GIVEN a backtest config with no explicit `execution_mode`
- WHEN the engine initializes
- THEN execution_mode defaults to `nautilus_trade_fill` and the backtest produces native fills via `SimulatedExchange`

#### Scenario: Compat mode explicitly selectable as fallback

- GIVEN `--execution-mode compat_fixed_slippage` is specified
- WHEN the engine initializes
- THEN the backtest runs in compat mode using `TradeSimulator`; result_class is `VALIDATED`; output includes a compatibility bridge label

#### Scenario: L2 fill mode hard-rejected regardless of gates

- GIVEN `--execution-mode nautilus_l2_fill` is selected
- WHEN the backtest initializes
- THEN the system hard-rejects with error "execution mode not supported for backtesting" regardless of gate state

#### Scenario: --allow-native-experimental flag removed

- GIVEN `--allow-native-experimental` is passed on the CLI
- WHEN the argument parser processes command-line options
- THEN the system reports an unknown argument error; the flag no longer exists

#### Scenario: allow_native_experimental API field removed

- GIVEN a run request body includes `allow_native_experimental`
- WHEN the API processes the request
- THEN the field is ignored or rejected per API versioning policy; it MUST NOT affect execution mode selection

### Requirement: Nautilus Order Submission

In `nautilus_trade_fill` mode, `YAMLSignalStrategy` MUST convert each signal into a Nautilus market order with deterministic quantity derived from sizing config (capital, leverage, convergence score). No `TradeSimulator` bookkeeping. This requirement is unchanged for backtest/paper/testnet. On the mainnet live path (`--real`/`--mainnet-exec`), the SAME `_submit_native_entry` / `_submit_native_exit` methods are invoked — the only difference is which exec client factory and gate instance are wired underneath; the order-construction and sizing logic MUST NOT branch on mainnet vs paper/testnet.

(Previously: this requirement only described backtest/paper submission; mainnet did not exist as a live target.)

#### Scenario: Long signal produces market order

- GIVEN strategy evaluates a LONG signal with sizing 0.01 BTC
- WHEN signal is dispatched in `nautilus_trade_fill` mode
- THEN a Nautilus `MarketOrder` with quantity=0.01 and side=BUY is submitted; strategy tracks correlation via client_order_id

#### Scenario: Short signal produces market order

- GIVEN strategy evaluates a SHORT signal with sizing 0.01 BTC
- WHEN signal is dispatched in `nautilus_trade_fill` mode
- THEN a Nautilus `MarketOrder` with quantity=0.01 and side=SELL is submitted

#### Scenario: Mainnet path reuses the identical order-construction code path

- GIVEN a `TradingNode` built via `--real`/`--mainnet-exec` that has passed all mainnet gates
- WHEN a signal fires and `_submit_native_entry` is invoked
- THEN the same order-construction and sizing code executes as in the paper/testnet path; only the underlying exec client (mainnet `BinanceLiveExecClientFactory`) and `ExecutionGate` instance (mainnet caps) differ

### Requirement: Fill and Position Lifecycle

`YAMLSignalStrategy` MUST handle Nautilus events — `on_order_filled`, `on_position_opened`, `on_position_changed`, `on_position_closed` — as the sole source of trade/PnL truth in `nautilus_trade_fill` mode. Equity curve MUST be built from cumulative fill events, not from a single-endpoint snapshot.

#### Scenario: Order fills produce position lifecycle events

- GIVEN a market order submitted by the strategy
- WHEN Nautilus `SimulatedExchange` fills the order
- THEN the strategy receives `on_order_filled` and `on_position_opened`; trade/PnL data is built from these events, not from `TradeSimulator`

#### Scenario: Position closes on exit signal

- GIVEN an open position and ExitManager produces an exit
- WHEN strategy handles exit in `nautilus_trade_fill` mode
- THEN a closing/reduce-only order is submitted; `on_position_closed` event provides final PnL

#### Scenario: Equity curve derived from fill events

- GIVEN a `nautilus_trade_fill` backtest with multiple trades
- WHEN the backtest completes
- THEN `all_equity` contains an entry for every fill event timestamp, with cumulative PnL computed from fill prices and fees; no single-endpoint approximation is used

#### Scenario: Close path uses Nautilus position events

- GIVEN an open position and SL/TP/trailing exit is triggered
- WHEN ExitManager submits a closing order
- THEN `on_position_closed` provides final PnL; the strategy does NOT compute PnL from indicator values or approximations

### Requirement: Native-Compat Parity Reporting

The system MUST report divergence between `nautilus_trade_fill` and `compat_fixed_slippage` explicitly. When native PnL, trade count, or timing diverges beyond tolerances, the metrics output MUST include a `parity_warnings` list with specific diverging fields. Divergence SHALL NOT be hidden or silently dropped.

#### Scenario: Native PnL diverges from compat beyond tolerance

- GIVEN a strategy run in both `nautilus_trade_fill` and `compat_fixed_slippage` modes
- WHEN native PnL differs from compat by more than 1%
- THEN metrics include `parity_warnings` with entry `pnl_divergence_pct: X.X%` and the native result is clearly labeled as divergent

#### Scenario: Native trade count matches compat

- GIVEN a strategy run in both execution modes on identical data
- WHEN trade counts match exactly
- THEN `parity_warnings` is empty for the trade_count field

### Requirement: Native Entry Sizing Uses Rolling Equity

`_native_entry_quantity()` in `YAMLSignalStrategy` MUST compute position size from `self._native_current_equity` (rolling equity, updated on every `on_position_closed` event) instead of `cfg.initial_capital` (frozen at run start). This is required for compat↔native fidelity: compat sizing through `TradeSimulator` also uses rolling account balance, so freezing capital at `initial_capital` breaks parity after trade 1.

`_native_current_equity` MUST be initialized to `cfg.initial_capital` before the first trade and MUST be updated to `initial_capital + cumulative_realized_pnl` on each `on_position_closed` event.

(Previously: `_native_entry_quantity()` used `cfg.initial_capital` throughout the backtest run, producing identical sizing for every trade regardless of prior PnL — breaking fidelity after the first fill.)

#### Scenario: First trade uses initial capital

- GIVEN a `nautilus_trade_fill` backtest starting with `initial_capital = 10000 USDT` and no prior trades
- WHEN the first entry signal fires and `_native_entry_quantity()` is called
- THEN the computed quantity equals `(initial_capital * position_pct * leverage) / entry_price`; `_native_current_equity` equals `initial_capital` at this point

#### Scenario: Sizing grows after a winning trade

- GIVEN a `nautilus_trade_fill` backtest where trade 1 closes with `realized_pnl = +200 USDT`
- WHEN `on_position_closed` is processed and trade 2's entry signal fires
- THEN `_native_current_equity` equals `initial_capital + 200`; the computed quantity for trade 2 is strictly greater than the quantity computed for trade 1 at the same `position_pct` and `entry_price`

#### Scenario: Sizing shrinks after a losing trade

- GIVEN a `nautilus_trade_fill` backtest where trade 1 closes with `realized_pnl = -150 USDT`
- WHEN `on_position_closed` is processed and trade 2's entry signal fires
- THEN `_native_current_equity` equals `initial_capital - 150`; the computed quantity for trade 2 is strictly less than the quantity computed for trade 1 at the same `position_pct` and `entry_price`

#### Scenario: Rolling equity survives multiple trades

- GIVEN a `nautilus_trade_fill` backtest with three sequential trades with PnL of +100, -80, +60 USDT
- WHEN all three `on_position_closed` events are processed
- THEN `_native_current_equity` after trade 3 equals `initial_capital + 80`; trade 4 sizing (if any) uses that accumulated equity

#### Scenario: Frozen-capital path is removed

- GIVEN any active code path in `_native_entry_quantity()`
- WHEN the method computes position size
- THEN `cfg.initial_capital` MUST NOT be the sole sizing input; only `_native_current_equity` is used after initialization

### Requirement: ExitManager Nautilus Integration

In `nautilus_trade_fill` mode, ExitManager MUST convert exit decisions into Nautilus closing orders (SL, TP1/TP2, trailing, max-hold, exit-condition, end-of-data force close). Low-before-high-close conservative ordering MUST be preserved when compatibility mode requires it.

#### Scenario: SL triggers closing order

- GIVEN open position and price hits SL level
- WHEN ExitManager evaluates stop-loss
- THEN a closing market order is submitted at Nautilus; position closes via event

#### Scenario: TP1 partial close

- GIVEN open position and price hits TP1
- WHEN ExitManager evaluates take-profit-one
- THEN a reduce-only order for partial quantity is submitted; position changed event reflects reduced size

### Requirement: Compatibility Mode Preservation

`compat_fixed_slippage` mode MUST produce identical trade history to the current `TradeSimulator` path. No regression in existing parity tests. Results from compat mode MUST include a label indicating compatibility bridge status. Compat mode MUST NOT be silently selected when native mode fails.

#### Scenario: Compat mode matches TradeSimulator — unchanged

- GIVEN same strategy, data, and config
- WHEN a backtest runs in `compat_fixed_slippage` mode
- THEN trades, PnL, and entry/exit prices match the legacy `TradeSimulator` within declared tolerances

#### Scenario: Compat mode labeled as bridge

- GIVEN any result from `compat_fixed_slippage` mode
- WHEN results are reported or logged
- THEN output MUST include a label indicating this is a compatibility bridge, not the canonical execution model

#### Scenario: No silent fallback from native to compat

- GIVEN `nautilus_trade_fill` is the effective execution mode (default or explicit)
- WHEN a backtest encounters a gate failure or error in the native path
- THEN the system hard-exits or produces `BLOCKED` result; it MUST NOT silently switch to `compat_fixed_slippage`

### Requirement: Real Position Reconciliation On Restart (Live Mainnet Path)

`run_live_nautilus.py` MUST provide a real-portfolio reconciliation routine — a sibling of `_reconcile_paper_state` — that, when the mainnet live path is active, reads the real exchange portfolio via the mainnet exec client's account/position query to reconcile a mid-trade open position on restart. This exercises a code path that the Sandbox (paper) reconciliation never exercises, because Sandbox has no external venue state to query. This requirement is additive: it introduces no change to `_reconcile_paper_state` itself or to the testnet Sandbox restart path.

#### Scenario: Restart with an open real position reconciles state

- GIVEN the mainnet runner restarts after a crash or intentional stop while a position was open on the real exchange
- WHEN startup reconciliation runs (after all mainnet gates pass)
- THEN the real exchange portfolio is queried and the strategy's internal position state (side, quantity, average entry) is set to match the venue-reported position before further signal evaluation resumes

#### Scenario: Restart with no open position is a no-op

- GIVEN the mainnet runner restarts and the real exchange reports no open position
- WHEN startup reconciliation runs
- THEN the strategy's internal position state remains flat and no reconciliation event fires

#### Scenario: Sandbox/testnet paths remain unaffected

- GIVEN a session started without `--real`/`--mainnet-exec`
- WHEN the runner restarts
- THEN the existing `_reconcile_paper_state` behavior (paper) is unchanged; no real-portfolio query occurs

---

### Requirement: `--real` / `--mainnet-exec` Runner Flag Contract

`run_live_nautilus.py` MUST accept a `--real` (alias `--mainnet-exec`) CLI flag. When present, the runner MUST: (1) resolve `environment` to mainnet/LIVE, (2) call `assert_mainnet_safe(environment, evidence)` before building `TradingNode`, (3) wire `BinanceLiveExecClientFactory` with a mainnet `BinanceExecClientConfig` (`environment=MAINNET`, `account_type=USDT_FUTURES`, mainnet API keys sourced exclusively from env vars), (4) inject a mainnet-capped `ExecutionGate`, and (5) configure a mainnet `LiveRiskEngineConfig` backstop. When the flag is absent, the existing paper (Sandbox) and `--testnet-exec` paths MUST remain byte-for-byte unchanged. `--real` and `--testnet-exec` MUST be mutually exclusive; passing both MUST fail argument parsing or hard-exit before any client is built.

#### Scenario: --real flag wires the mainnet client behind the gate chain

- GIVEN `run_live_nautilus.py --real` (or `--mainnet-exec`) is passed with a valid environment, `MAINNET_EXEC_ENABLED=true`, and valid evidence
- WHEN the `TradingNode` is built
- THEN `assert_mainnet_safe` is called and passes before build
- AND the exec client is `BinanceLiveExecClientFactory` with `environment=MAINNET`
- AND a mainnet-capped `ExecutionGate` and mainnet `LiveRiskEngineConfig` are wired

#### Scenario: --real absent — existing paths unchanged

- GIVEN `run_live_nautilus.py` started WITHOUT `--real`/`--mainnet-exec`
- WHEN the `TradingNode` is built
- THEN behavior is identical to the pre-existing paper/testnet paths; no mainnet config, client, or gate is instantiated

#### Scenario: --real and --testnet-exec together are rejected

- GIVEN `run_live_nautilus.py --real --testnet-exec` is passed
- WHEN argument parsing (or an early startup assertion) runs
- THEN the process fails fast (parser error or hard exit) before any client is built

### Requirement: Experimental Mode Guardrails

Execution modes follow a three-state gate model based on fidelity gate results in `fidelity_gates_summary.json` for `nautilus_trade_fill`:

| Gate State | `nautilus_trade_fill` | `compat_fixed_slippage` | `nautilus_l2_fill` / unsupported |
|------------|----------------------|--------------------------|----------------------------------|
| All gates passed | Canonical (no warning, `VALIDATED`) | Fallback (`VALIDATED`) | Hard-reject |
| Any gate failed | Hard-reject (no run) | Fallback (`VALIDATED`) | Hard-reject |
| Gates untested | Run proceeds, `EXPERIMENTAL` (no edge claim) | Fallback (`VALIDATED`) | Hard-reject |

The `untested` state covers: missing `fidelity_gates_summary.json`, gates skipped due to config/venv mismatch, unreadable summary files, or legacy-format summaries. Since `nautilus_trade_fill` is the default, the backtest proceeds through `untested` gates (no interactive warning) but `result_class` is set to `EXPERIMENTAL` — meaning the output carries no edge claim. Only `failed` gates hard-block the run. `compat_fixed_slippage` always produces `VALIDATED` results regardless of gate state.

#### Scenario: Default native mode with all gates passed — VALIDATED

- GIVEN `nautilus_trade_fill` is selected (default or explicit) and all four fidelity gates pass
- WHEN the backtest runs
- THEN `result_class` is `VALIDATED`; no experimental label or warning in output

#### Scenario: Default native mode with failed gates — hard-reject

- GIVEN `nautilus_trade_fill` is selected and at least one fidelity gate has failed
- WHEN the backtest initializes
- THEN the system hard-exits with a non-zero exit code listing which gate(s) failed; no backtest runs

#### Scenario: Compat mode always VALIDATED

- GIVEN `compat_fixed_slippage` is selected explicitly
- WHEN the backtest runs regardless of gate state
- THEN `result_class` is `VALIDATED`; no gate checks are enforced for compat mode

#### Scenario: Default native mode with gates untested — EXPERIMENTAL

- GIVEN `nautilus_trade_fill` is selected (default or explicit) and `fidelity_gates_summary.json` reports `gate_status: "untested"` (missing, skipped, or unreadable)
- WHEN the backtest runs
- THEN the run proceeds without blocking; `result_class` is `EXPERIMENTAL`; `gate_status` is recorded in metrics for auditability

#### Scenario: Native mode gate_state recorded in metrics

- GIVEN a `nautilus_trade_fill` backtest that completes successfully (whether gates passed or untested)
- WHEN metrics are written
- THEN `gate_status` and `gate_metadata` reflect the actual gate state from `fidelity_gates_summary.json`; `result_class` is determined by the three-state model above

#### Scenario: L2 fill or unsupported mode — always hard-reject

- GIVEN `nautilus_l2_fill` or an unsupported execution mode is selected
- WHEN the backtest initializes
- THEN the system MUST hard-reject regardless of gate state with an error: "execution mode not supported for backtesting"

#### Scenario: Strategy-specific minimal actor plan guardrail

- GIVEN a backtest uses the VAH-specific minimal actor plan
- WHEN results are output
- THEN metadata MUST include a warning: "experimental minimal actor plan — not for trust/edge claims"