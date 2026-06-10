# Testnet Execution Safety Specification

> Change: nautilus-testnet-execution-readiness · WU 4.5
> Capability: testnet-execution-safety (NEW — no prior spec)

## Purpose

Define what MUST be true after WU 4.5 lands: Binance USD-M Futures TESTNET execution
is reachable via a single CLI flag, behind a defense-in-depth safety layer that defaults
to submitting NO real orders. The strategy native order path and all prior fidelity
guarantees remain unchanged.

---

## Requirements

### Requirement: Exec Client Swaps on --testnet-exec Flag; Paper Path Unchanged Without It

When `run_live_nautilus.py` is started with `--testnet-exec`, the node MUST wire
`BinanceExecClientConfig(account_type=USDT_FUTURES, environment=TESTNET,
futures_leverages={"BTCUSDT": leverage})` and `BinanceLiveExecClientFactory`.
API keys MUST be read from environment variables, never hardcoded.
Without `--testnet-exec`, the existing Sandbox paper path MUST be byte-for-byte
unchanged. The strategy's `_submit_native_entry` / `_submit_native_exit` methods
MUST NOT change; the exec client swap is config-only.

#### Scenario: Flag present — Binance testnet client wired

- GIVEN `run_live_nautilus.py` started with `--testnet-exec`
- WHEN the `TradingNode` is built
- THEN the exec client is `BinanceLiveExecClientFactory` with `environment=TESTNET` and `account_type=USDT_FUTURES`
- AND `futures_leverages={"BTCUSDT": <configured leverage>}` is set
- AND API keys are sourced exclusively from `os.getenv(...)` (not hardcoded)

#### Scenario: Flag absent — Sandbox paper path unchanged

- GIVEN `run_live_nautilus.py` started WITHOUT `--testnet-exec`
- WHEN the `TradingNode` is built
- THEN the exec client is the pre-existing Sandbox/paper client (identical to pre-WU-4.5 behavior)
- AND no testnet config or factory is instantiated

---

### Requirement: ExecutionGate Defaults Block All Order Submission

`ExecutionGate` MUST default to `enabled=False` and `dry_run=True`. With either
default active, `submit_order` MUST NOT be called downstream. `dry_run=True` MUST
log the intended order at WARNING level with reason `"dry_run"`. The gate MUST be
checked at both `_submit_native_entry` and `_submit_native_exit` sites.

#### Scenario: Default gate (enabled=False) blocks entry and exit

- GIVEN `ExecutionGate(enabled=False, dry_run=True)` (defaults)
- WHEN `_submit_native_entry` or `_submit_native_exit` is called
- THEN `submit_order` is NOT invoked
- AND a WARNING log entry is emitted with reason `"disabled"`

#### Scenario: dry_run=True blocks submission but logs intent

- GIVEN `ExecutionGate(enabled=True, dry_run=True)`
- WHEN `_submit_native_entry` is called
- THEN `submit_order` is NOT invoked
- AND a WARNING log entry describes the intended order (symbol, side, quantity)

#### Scenario: Both gates lifted — submission allowed

- GIVEN `ExecutionGate(enabled=True, dry_run=False)` and all caps satisfied
- WHEN `_submit_native_entry` is called for an allowed symbol within limits
- THEN `submit_order` IS invoked

---

### Requirement: Position Cap, Kill Switch, Whitelist, and Leverage Guard

The `ExecutionGate` MUST enforce four additional guards:

| Guard | Block condition |
|-------|-----------------|
| `max_position_usdt` | Proposed notional > cap |
| `max_daily_loss_usdt` | Cumulative realized loss for session exceeds cap → `enabled` flips `False` permanently for session |
| `allowed_symbols` | Instrument not in whitelist |
| leverage guard | Requested leverage > configured maximum |

Every blocked submission MUST emit a WARNING log with the specific reason.

#### Scenario: Position cap blocks oversized order

- GIVEN `max_position_usdt = 500` and proposed notional = 600 USDT
- WHEN the gate evaluates the order
- THEN `submit_order` is NOT called; WARNING logged with reason `"over_position_cap"`

#### Scenario: Daily loss breach flips kill switch

- GIVEN `max_daily_loss_usdt = 50` and session cumulative loss reaches 51 USDT
- WHEN the gate checks the daily loss state
- THEN `enabled` is set to `False` for the remainder of the session
- AND all subsequent calls to the gate are blocked with reason `"kill_switch_triggered"`

#### Scenario: Symbol not in whitelist blocks order

- GIVEN `allowed_symbols = {"BTCUSDT-PERP.BINANCE"}` and order for `ETHUSDT-PERP.BINANCE`
- WHEN the gate evaluates the order
- THEN `submit_order` is NOT called; WARNING logged with reason `"symbol_not_allowed"`

---

### Requirement: Real-Capital Block — Hard TESTNET Assertion Before Node Build

When `--testnet-exec` is used, `run_live_nautilus.py` MUST assert `environment == TESTNET`
before building the `TradingNode`. Any config or key set that targets mainnet MUST
cause a hard exit (non-zero return code) with an error message. API keys MUST NEVER
appear in any log line, exception message, or stdout output.

#### Scenario: Mainnet environment detected — hard exit, no node built

- GIVEN `--testnet-exec` is set but config resolves to a mainnet endpoint
- WHEN the startup assertion runs
- THEN the process exits with a non-zero return code before `TradingNode` is instantiated
- AND the error message identifies the environment mismatch without revealing key values

#### Scenario: API keys absent from all log output

- GIVEN any run (with or without `--testnet-exec`)
- WHEN any log line, exception traceback, or stdout output is captured
- THEN no string matching `BINANCE_FUTURES_TESTNET_API_KEY` or `BINANCE_FUTURES_TESTNET_SECRET` values appears

---

### Requirement: Nautilus RiskEngine Backstop Is Always Configured

When `--testnet-exec` is used, `LiveRiskEngineConfig` MUST set `max_order_submit_rate`
and `max_notional_per_order` caps. `bypass` MUST NEVER be `True`.

#### Scenario: RiskEngine config has rate and notional caps; bypass is False

- GIVEN a `TradingNode` built with `--testnet-exec`
- WHEN the `LiveRiskEngineConfig` is inspected
- THEN `max_order_submit_rate` is set (e.g. `"5/00:00:01"`)
- AND `max_notional_per_order` contains at least `{"BTCUSDT-PERP.BINANCE": <cap USDT>}`
- AND `bypass` is `False`

---

### Requirement: Gate Unit Tests Run in CI; Smoke Test Skipped Without Keys

`backend_nautilus/tests/test_execution_gate.py` MUST run in CI without network access
and cover: defaults-block, dry-run-block, enabled+live-allow, position-cap, kill-switch,
whitelist, TESTNET assertion. `backend_nautilus/tests/test_testnet_smoke.py` MUST be
decorated with `pytest.mark.skipif` on absence of `BINANCE_FUTURES_TESTNET_API_KEY`
and MUST NOT be collected by the default `pytest` invocation.

#### Scenario: Gate tests execute in CI without network

- GIVEN a CI environment with no `BINANCE_FUTURES_TESTNET_API_KEY` set
- WHEN `pytest backend_nautilus/tests/test_execution_gate.py` is run via `.venv-nautilus`
- THEN all gate unit tests pass and no network call is made

#### Scenario: Smoke test skipped when key absent

- GIVEN no `BINANCE_FUTURES_TESTNET_API_KEY` in environment
- WHEN `pytest backend_nautilus/tests/test_testnet_smoke.py` is run
- THEN the test is skipped (not failed)

---

## Hard Constraints (Non-Negotiable)

1. **Fidelity inviolable**: `_submit_native_entry`/`_submit_native_exit` MUST be unchanged.
   The ExecutionGate is a pre-submit guard only — no changes to signal, indicator, or strategy logic.
2. **Secrets never logged**: API keys MUST NOT appear in any log line or traceback.
3. **Tests require nautilus venv**: all `backend_nautilus/tests/` MUST be run via `.venv-nautilus` (Python 3.14).
4. **Paper/backtest unaffected**: without `--testnet-exec`, every prior behavior is byte-for-byte identical.

---

## Non-Goals (out of WU 4.5 scope)

- Mainnet / real capital deployment.
- WU 4.6 paper→live promotion doc.
- Phase 5 L2/depth fills.
- Mid-trade-restart reconciliation.
- Signal, indicator, or YAML strategy schema changes.
- `compat_fixed_slippage` changes.
