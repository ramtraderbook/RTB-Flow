# Delta for Execution

## MODIFIED Requirements

### Requirement: Nautilus Order Submission

In `nautilus_trade_fill` mode, `YAMLSignalStrategy` MUST convert each signal into a
Nautilus market order with deterministic quantity derived from sizing config
(capital, leverage, convergence score). No `TradeSimulator` bookkeeping. This
requirement is unchanged for backtest/paper/testnet. On the mainnet live path
(`--real`/`--mainnet-exec`), the SAME `_submit_native_entry` / `_submit_native_exit`
methods are invoked — the only difference is which exec client factory and gate
instance are wired underneath; the order-construction and sizing logic MUST NOT
branch on mainnet vs paper/testnet.
(Previously: this requirement only described backtest/paper submission; mainnet did
not exist as a live target.)

#### Scenario: Long signal produces market order

- GIVEN strategy evaluates a LONG signal with sizing 0.01 BTC
- WHEN signal is dispatched in `nautilus_trade_fill` mode
- THEN a Nautilus `MarketOrder` with quantity=0.01 and side=BUY is submitted; strategy tracks correlation via client_order_id

#### Scenario: Short signal produces market order

- GIVEN strategy evaluates a SHORT signal with sizing 0.01 BTC
- WHEN signal is dispatched in `nautilus_trade_fill` mode
- THEN a Nautilus `MarketOrder` with quantity=0.01 and side=SELL is submitted

#### Scenario: Mainnet path reuses the identical order-construction code path

- GIVEN a `TradingNode` built via `--real`/`--mainnet-exec` that has passed all
  mainnet gates
- WHEN a signal fires and `_submit_native_entry` is invoked
- THEN the same order-construction and sizing code executes as in the paper/testnet
  path; only the underlying exec client (mainnet `BinanceLiveExecClientFactory`) and
  `ExecutionGate` instance (mainnet caps) differ

---

### Requirement: Real Position Reconciliation On Restart (Live Mainnet Path)

`run_live_nautilus.py` MUST provide a real-portfolio reconciliation routine — a
sibling of `_reconcile_paper_state` — that, when the mainnet live path is active,
reads the real exchange portfolio via the mainnet exec client's account/position
query to reconcile a mid-trade open position on restart. This exercises a code path
that the Sandbox (paper) reconciliation never exercises, because Sandbox has no
external venue state to query. This requirement is additive: it introduces no
change to `_reconcile_paper_state` itself or to the testnet Sandbox restart path.

#### Scenario: Restart with an open real position reconciles state

- GIVEN the mainnet runner restarts after a crash or intentional stop while a
  position was open on the real exchange
- WHEN startup reconciliation runs (after all mainnet gates pass)
- THEN the real exchange portfolio is queried and the strategy's internal position
  state (side, quantity, average entry) is set to match the venue-reported position
  before further signal evaluation resumes

#### Scenario: Restart with no open position is a no-op

- GIVEN the mainnet runner restarts and the real exchange reports no open position
- WHEN startup reconciliation runs
- THEN the strategy's internal position state remains flat and no reconciliation
  event fires

#### Scenario: Sandbox/testnet paths remain unaffected

- GIVEN a session started without `--real`/`--mainnet-exec`
- WHEN the runner restarts
- THEN the existing `_reconcile_paper_state` behavior (paper) is unchanged; no
  real-portfolio query occurs

---

### Requirement: `--real` / `--mainnet-exec` Runner Flag Contract

`run_live_nautilus.py` MUST accept a `--real` (alias `--mainnet-exec`) CLI flag.
When present, the runner MUST: (1) resolve `environment` to mainnet/LIVE, (2) call
`assert_mainnet_safe(environment, evidence)` before building `TradingNode`, (3) wire
`BinanceLiveExecClientFactory` with a mainnet `BinanceExecClientConfig`
(`environment=MAINNET`, `account_type=USDT_FUTURES`, mainnet API keys sourced
exclusively from env vars), (4) inject a mainnet-capped `ExecutionGate`, and (5)
configure a mainnet `LiveRiskEngineConfig` backstop. When the flag is absent, the
existing paper (Sandbox) and `--testnet-exec` paths MUST remain byte-for-byte
unchanged. `--real` and `--testnet-exec` MUST be mutually exclusive; passing both
MUST fail argument parsing or hard-exit before any client is built.

#### Scenario: --real flag wires the mainnet client behind the gate chain

- GIVEN `run_live_nautilus.py --real` (or `--mainnet-exec`) is passed with a valid
  environment, `MAINNET_EXEC_ENABLED=true`, and valid evidence
- WHEN the `TradingNode` is built
- THEN `assert_mainnet_safe` is called and passes before build
- AND the exec client is `BinanceLiveExecClientFactory` with `environment=MAINNET`
- AND a mainnet-capped `ExecutionGate` and mainnet `LiveRiskEngineConfig` are wired

#### Scenario: --real absent — existing paths unchanged

- GIVEN `run_live_nautilus.py` started WITHOUT `--real`/`--mainnet-exec`
- WHEN the `TradingNode` is built
- THEN behavior is identical to the pre-existing paper/testnet paths; no mainnet
  config, client, or gate is instantiated

#### Scenario: --real and --testnet-exec together are rejected

- GIVEN `run_live_nautilus.py --real --testnet-exec` is passed
- WHEN argument parsing (or an early startup assertion) runs
- THEN the process fails fast (parser error or hard exit) before any client is built
