# Testnet Execution Safety Specification

> Capability: testnet-execution-safety (WU 4.5 — Nautilus Testnet Execution Readiness)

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
log the intended order at WARNING level with reason "dry_run". The gate MUST be
checked at both `_submit_native_entry` and `_submit_native_exit` sites.

#### Scenario: Default gate (enabled=False) blocks entry and exit

- GIVEN `ExecutionGate(enabled=False, dry_run=True)` (defaults)
- WHEN `_submit_native_entry` or `_submit_native_exit` is called
- THEN `submit_order` is NOT invoked
- AND a WARNING log entry is emitted with reason "disabled"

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
- THEN `submit_order` is NOT called; WARNING logged with reason "over_position_cap"

#### Scenario: Daily loss breach flips kill switch

- GIVEN `max_daily_loss_usdt = 50` and session cumulative loss reaches 51 USDT
- WHEN the gate checks the daily loss state
- THEN `enabled` is set to `False` for the remainder of the session
- AND all subsequent calls to the gate are blocked with reason "kill_switch_triggered"

#### Scenario: Symbol not in whitelist blocks order

- GIVEN `allowed_symbols = {"BTCUSDT-PERP.BINANCE"}` and order for `ETHUSDT-PERP.BINANCE`
- WHEN the gate evaluates the order
- THEN `submit_order` is NOT called; WARNING logged with reason "symbol_not_allowed"

---

### Requirement: Real-Capital Block — Hard TESTNET Assertion Before Node Build

When `--testnet-exec` is used, `run_live_nautilus.py` MUST assert `environment == TESTNET` before building the `TradingNode`. Any config or key set that targets mainnet MUST cause a hard exit (non-zero return code) with an error message. API keys MUST NEVER appear in any log line, exception message, or stdout output. `TESTNET_*` environment variables (`TESTNET_EXEC_ENABLED`, `TESTNET_EXEC_DRY_RUN`, `BINANCE_FUTURES_TESTNET_API_KEY`, `BINANCE_FUTURES_TESTNET_API_SECRET`, and any `TESTNET_MAX_*` caps) MUST NEVER be readable by, or used as a fallback for, the mainnet execution path (`--real`/`--mainnet-exec`, `assert_mainnet_safe`, or the mainnet `ExecutionGate`/`LiveRiskEngineConfig`). This mirrors the equivalent constraint on the mainnet side (see `mainnet-execution-safety`): the two variable namespaces are strictly partitioned with no cross-reads in either direction.

(Previously: this requirement only asserted the testnet-vs-mainnet environment check; it did not yet need to state a cross-namespace isolation invariant because no mainnet execution path existed.)

#### Scenario: Mainnet environment detected — hard exit, no node built

- GIVEN `--testnet-exec` is set but config resolves to a mainnet endpoint
- WHEN the startup assertion runs
- THEN the process exits with a non-zero return code before `TradingNode` is instantiated
- AND the error message identifies the environment mismatch without revealing key values

#### Scenario: API keys absent from all log output

- GIVEN any run (with or without `--testnet-exec`)
- WHEN any log line, exception traceback, or stdout output is captured
- THEN no string matching `BINANCE_FUTURES_TESTNET_API_KEY` or `BINANCE_FUTURES_TESTNET_API_SECRET` values appears

#### Scenario: Mainnet path never reads TESTNET_* vars

- GIVEN `TESTNET_EXEC_ENABLED=true` and valid `BINANCE_FUTURES_TESTNET_API_KEY`/ `_SECRET` are set, and no `MAINNET_*` vars are set
- WHEN the mainnet execution path (`--real`/`--mainnet-exec`) resolves its own config (enabled flag, dry_run flag, API keys)
- THEN none of the `TESTNET_*` values are consulted or substituted; the mainnet path resolves to its own defaults (`enabled=false`, `dry_run=true`, no keys) and `assert_mainnet_safe` hard-exits per its own gate chain

#### Scenario: Testnet path never reads MAINNET_* vars

- GIVEN `MAINNET_EXEC_ENABLED=true` and mainnet API keys are set, and no `TESTNET_*` vars are set
- WHEN the `--testnet-exec` path resolves its own config
- THEN none of the `MAINNET_*` values are consulted or substituted; the testnet path resolves to its own defaults and behaves exactly as if no mainnet vars existed

---

### Requirement: Nautilus RiskEngine Backstop Is Always Configured

When `--testnet-exec` is used, `LiveRiskEngineConfig` MUST set `max_order_submit_rate`
and `max_notional_per_order` caps. `bypass` MUST NEVER be `True`.

#### Scenario: RiskEngine config has rate and notional caps; bypass is False

- GIVEN a `TradingNode` built with `--testnet-exec`
- WHEN the `LiveRiskEngineConfig` is inspected
- THEN `max_order_submit_rate` is set (e.g. "5/00:00:01")
- AND `max_notional_per_order` contains at least `{"BTCUSDT-PERP.BINANCE": <cap USDT>}`
- AND `bypass` is `False`

---

### Requirement: Gate Unit Tests Run in CI; Smoke Test Skipped Without Keys

`backend_nautilus/tests/test_execution_gate.py` MUST run in CI without network access
and cover: defaults-block, dry-run-block, enabled+live-allow, position-cap, kill-switch,
whitelist, TESTNET assertion. `backend_nautilus/tests/test_testnet_smoke.py` MUST be
decorated with `pytest.mark.testnet_smoke` (in addition to the skipif on absence of
`BINANCE_FUTURES_TESTNET_API_KEY`) and MUST NOT be collected by the default `pytest`
invocation.

The fidelity gate runner (`run_fidelity_gates.py`) and the CI workflow step MUST:
- Execute the marker explicitly: `-m testnet_smoke`
- Remap SKIP exit status to "passed" in the gate summary/report (so "no keys" CI is green per R03)
- Treat any FAIL/ERROR from the marker as blocking failure (R03)

#### Scenario: Gate tests execute in CI without network

- GIVEN a CI environment with no `BINANCE_FUTURES_TESTNET_API_KEY` set
- WHEN `pytest backend_nautilus/tests/test_execution_gate.py` is run via `.venv-nautilus`
- THEN all gate unit tests pass and no network call is made

#### Scenario: Smoke test skipped when key absent (now also CI gate tolerant green)

- GIVEN no `BINANCE_FUTURES_TESTNET_API_KEY` in environment
- WHEN `pytest backend_nautilus/tests/test_testnet_smoke.py` (or via gate runner with -m) is run
- THEN the test is skipped (not failed)
- AND the gate summary reports the skip as "passed (skipped-tolerant)" → overall green (R03)

#### Scenario: CI blocks on smoke failure (B4 R03)

- GIVEN a deliberate break in the smoke harness (e.g. missing assert on realized_pnl)
- WHEN the nautilus-testnet-smoke-gate step or direct -m run executes
- THEN the step fails hard (non-zero), CI red, promotion blocked until fixed

#### Scenario: Happy path under sim keys (B4 R01)

- GIVEN `BINANCE_FUTURES_TESTNET_API_KEY` present (sim or CI secret)
- WHEN the smoke runs via subprocess under the gate (tiny capital/leverage, --testnet-exec)
- THEN all 9 observables are asserted: gate injection (enabled=True, dry_run=True), submission/intent logged, on_position_opened, on_position_closed with realized_pnl non-null, no orphans/clean exit
- AND test/gate exits 0 (green)

---

### Requirement: Automated Smoke Asserts the 9-Step Checklist Observables (B4 — R01)

A narrow pytest (subprocess harness) MUST exist that, when provided TESTNET keys and run under the fidelity gate, asserts the 9 observables from the manual checklist in WU 4.5:
- gate injection: `ExecutionGate(enabled=True, dry_run=True)` is wired
- submission intent logged (WARNING with "dry_run" or equivalent, symbol/side/qty)
- on_position_opened event received
- on_position_closed event received
- realized_pnl on close is non-null
- no orphan fills / clean exit (stale positions == 0 post-run)
- safety: TESTNET env, tiny capital/leverage used in harness, no mainnet path taken

The test MUST be decorated `@pytest.mark.testnet_smoke` and skipped (not failed) when `BINANCE_FUTURES_TESTNET_API_KEY` absent.

The fidelity gate runner and CI yml step MUST execute the marker explicitly and remap clean SKIP to "passed" for green status when no keys (R03).

#### Scenario: Happy path under sim keys (subprocess)

- GIVEN `BINANCE_FUTURES_TESTNET_API_KEY` present
- WHEN `pytest -m testnet_smoke --tb=line` (or via gate runner) runs the smoke under `.venv-nautilus`
- THEN all 9 observables are asserted true (via log/stdout parsing or side-effect checks)
- AND test exits 0

#### Scenario: No keys → skipped green (R03)

- GIVEN no TESTNET key in env
- WHEN the smoke collection/run happens
- THEN the test is marked SKIPPED (not ERROR/FAIL)
- AND the gate summary treats the skip as "passed (skipped-tolerant)" → green (R03)

#### Scenario: Break the smoke (e.g. force fail assert) → red (R03)

- GIVEN a deliberate break in the harness or runner (e.g. remove a key assert or force wrong pnl)
- WHEN gate runs
- THEN the step fails hard (non-zero), CI blocks

### Requirement: TESTNET-Only + Dry-Run + Tiny-Caps Invariants (B4 — R02)

The smoke harness and any quick guard MUST enforce (via code + docs):
- `environment == TESTNET` (hard assert in runner path)
- `ExecutionGate(dry_run=True)` by default for the smoke
- Capital/leverage tiny (e.g. --capital 10 --leverage 1) in the subprocess invocation
- Impossible for this test to target mainnet or submit real-size orders (enforced by construction; keys are TESTNET keys)

No code path in the smoke or gate extension may relax these.

#### Scenario: Smoke cannot leak to mainnet

- GIVEN any invocation of the smoke test
- THEN the command line + env + runner asserts TESTNET; any mainnet resolution causes hard exit before TradingNode

#### Scenario: Gate remains dry_run in smoke context

- GIVEN smoke runs
- THEN the injected gate has dry_run=True (intent logged, no submit_order called for the smoke itself)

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
