# Delta for Mainnet Execution Safety

## ADDED Requirements

### Requirement: Real-Capital Block — Hard MAINNET Assertion Before Node Build

`assert_mainnet_safe(environment, evidence)` MUST be a pure, module-level function
(importable and testable in CI without a full Nautilus install, mirroring
`assert_testnet_safe`). It MUST proceed (return without exiting) ONLY when ALL of
the following hold simultaneously:

1. `environment` resolves to LIVE/mainnet (not TESTNET, not None).
2. `MAINNET_EXEC_ENABLED=true` is set.
3. `evidence` — a recorded sustained-testnet evidence artifact — is present, readable,
   and validates against the documented schema/threshold.

If ANY of the three conditions is false, the process MUST hard-exit with `sys.exit(2)`
before any `TradingNode` is instantiated. The error message MUST identify which gate(s)
failed WITHOUT revealing API key values. This is the inverse of `assert_testnet_safe`:
where the testnet guard fails closed on anything NOT testnet, this guard fails closed
on anything NOT (mainnet AND enabled AND evidence-backed).

#### Scenario: Non-mainnet environment — hard exit, no node built

- GIVEN `--real`/`--mainnet-exec` is set but config resolves to TESTNET or an
  unresolved/None environment
- WHEN the startup assertion runs
- THEN the process exits with code 2 before `TradingNode` is instantiated
- AND the error message identifies the environment mismatch without revealing key values

#### Scenario: MAINNET_EXEC_ENABLED absent or false — hard exit

- GIVEN environment resolves to mainnet but `MAINNET_EXEC_ENABLED` is unset or `false`
- WHEN the startup assertion runs
- THEN the process exits with code 2 before `TradingNode` is instantiated
- AND the error message states the enable flag is missing/false

#### Scenario: Evidence artifact missing or invalid — hard exit

- GIVEN environment resolves to mainnet and `MAINNET_EXEC_ENABLED=true`
- AND no sustained-testnet evidence artifact exists at the configured path, OR the
  artifact exists but fails schema/threshold validation
- WHEN the startup assertion runs
- THEN the process exits with code 2 before `TradingNode` is instantiated
- AND the error message identifies "evidence gate failed" without revealing key values

#### Scenario: All three gates satisfied — assertion passes

- GIVEN environment resolves to mainnet, `MAINNET_EXEC_ENABLED=true`, and a valid
  evidence artifact is present
- WHEN the startup assertion runs
- THEN `assert_mainnet_safe` returns normally and `TradingNode` build proceeds
  (subject to the remaining ExecutionGate/RiskEngine gates below)

#### Scenario: API keys absent from all log output

- GIVEN any run of `assert_mainnet_safe` or the mainnet client-build path (success or
  failure)
- WHEN any log line, exception traceback, or stdout output is captured
- THEN no string matching `BINANCE_API_KEY` or `BINANCE_API_SECRET` values appears

---

### Requirement: MAINNET_* Env Vars Are Strictly Separate From TESTNET_*

The system MUST define `MAINNET_EXEC_ENABLED`, `MAINNET_EXEC_DRY_RUN`,
`MAINNET_MAX_POSITION_USDT`, `MAINNET_MAX_DAILY_LOSS_USDT`, and `MAINNET_MAX_LEVERAGE`
as env vars fully independent of their `TESTNET_*` counterparts. No code path MAY read
a `TESTNET_*` var to populate a mainnet config field, or vice versa. There MUST be no
shared fallback/default resolution between the two namespace families.
`MAINNET_EXEC_ENABLED` and `MAINNET_EXEC_DRY_RUN` MUST each default to values that
guarantee zero orders when unset: `MAINNET_EXEC_ENABLED` defaults `false`,
`MAINNET_EXEC_DRY_RUN` defaults `true`.

#### Scenario: Testnet var cannot arm mainnet

- GIVEN `TESTNET_EXEC_ENABLED=true` is set and `MAINNET_EXEC_ENABLED` is unset
- WHEN the mainnet config resolves its `enabled` field
- THEN the mainnet path reads `false` (its own default) — the testnet value is NEVER
  consulted as a fallback

#### Scenario: Mainnet var cannot arm testnet

- GIVEN `MAINNET_EXEC_ENABLED=true` is set and `TESTNET_EXEC_ENABLED` is unset
- WHEN the testnet config resolves its `enabled` field
- THEN the testnet path reads `false` (its own default) — the mainnet value is NEVER
  consulted as a fallback

#### Scenario: Defaults guarantee zero orders

- GIVEN a fresh environment with none of the `MAINNET_*` vars set
- WHEN the mainnet execution config is loaded
- THEN `enabled=false` and `dry_run=true` are the resolved values

---

### Requirement: Mainnet ExecutionGate Enforces Tighter Risk Caps

The mainnet execution path MUST use an `ExecutionGate` (or a mainnet-specialized
variant reusing the same `allow_entry`/`allow_exit` check-order contract as the
testnet gate) configured with `MAINNET_MAX_POSITION_USDT`, `MAINNET_MAX_DAILY_LOSS_USDT`,
and `MAINNET_MAX_LEVERAGE`. These caps MUST default to values strictly tighter than
(less than or equal to) the testnet defaults (`max_position_usdt=500`,
`max_daily_loss_usdt=50`, `max_leverage=5`), reflecting real-capital risk tolerance.
The gate MUST default `enabled=False`, `dry_run=True` regardless of any testnet gate
state. A daily-loss breach MUST latch the kill switch for the mainnet session
identically to the testnet gate's behavior (`allow_exit` remains available to flatten).

#### Scenario: Mainnet gate defaults block all submission

- GIVEN a mainnet `ExecutionGate` with defaults (`enabled=False`, `dry_run=True`)
- WHEN `_submit_native_entry` or `_submit_native_exit` is called on the mainnet path
- THEN `submit_order` is NOT invoked
- AND a WARNING log entry is emitted with the specific block reason

#### Scenario: Mainnet caps are tighter than testnet caps

- GIVEN the mainnet gate's default configuration
- WHEN compared field-by-field against the testnet gate's default configuration
- THEN `max_position_usdt`, `max_daily_loss_usdt` are each ≤ the testnet default value

#### Scenario: Mainnet kill switch latches on daily-loss breach

- GIVEN `MAINNET_MAX_DAILY_LOSS_USDT` cap and session cumulative loss reaches or
  exceeds it
- WHEN the gate checks the daily loss state
- THEN `enabled` is set to `False` for the remainder of the session
- AND subsequent entry calls are blocked with reason "kill_switch_triggered"
- AND `allow_exit` still permits flattening the open position

---

### Requirement: Nautilus RiskEngine Backstop Configured for Mainnet

When mainnet execution is armed, `LiveRiskEngineConfig` MUST set
`max_order_submit_rate` and `max_notional_per_order` caps sized for mainnet risk
tolerance (independent values from the testnet `LiveRiskEngineConfig`). `bypass`
MUST NEVER be `True`.

#### Scenario: Mainnet RiskEngine has independent caps; bypass is False

- GIVEN a `TradingNode` built with `--real`/`--mainnet-exec`
- WHEN the `LiveRiskEngineConfig` is inspected
- THEN `max_order_submit_rate` is set
- AND `max_notional_per_order` contains at least `{"BTCUSDT-PERP.BINANCE": <mainnet cap USDT>}`
- AND `bypass` is `False`
- AND these values are configured independently of any testnet `LiveRiskEngineConfig`

---

### Requirement: Mainnet Arming Is CLI-Only With Explicit Operator Confirmation

Arming mainnet execution (setting `MAINNET_EXEC_ENABLED=true` and/or launching with
`--real`/`--mainnet-exec` and `dry_run=false`) MUST be reachable ONLY via a local CLI
invocation of `run_live_nautilus.py` combined with the operator-set environment
variables. No HTTP endpoint MAY accept a request parameter, body field, or query
string value that arms mainnet mode, sets `MAINNET_EXEC_ENABLED`, or flips mainnet
`dry_run` to `false`. Any HTTP request attempting to select a mainnet mode MUST be
refused before any subprocess is spawned.

#### Scenario: HTTP request cannot arm mainnet

- GIVEN a client POSTs `/api/nautilus/live/start` with `{"mode": "real"}` or
  `{"mode": "mainnet"}` (or any equivalent field requesting mainnet execution)
- WHEN the request is processed
- THEN the backend refuses with HTTP 400/403 (mode not permitted over HTTP)
- AND no subprocess is spawned with mainnet flags

#### Scenario: CLI + env is the only arming path

- GIVEN an operator runs `run_live_nautilus.py --real --mainnet-exec` locally with
  `MAINNET_EXEC_ENABLED=true`, `MAINNET_EXEC_DRY_RUN=false`, and a valid evidence
  artifact
- WHEN the process starts
- THEN mainnet arming proceeds through `assert_mainnet_safe` and the gate chain
- AND no HTTP-originated code path could have produced the same effect

---

### Requirement: Real Position Reconciliation On Restart

On a mainnet-armed restart, the runner MUST read the real exchange portfolio (via
the mainnet exec client's account/position query) to reconcile any mid-trade open
position, mirroring the intent of `_reconcile_paper_state` but reading real venue
state instead of the local paper snapshot. This path MUST be exercised only when
`--real`/`--mainnet-exec` is active; the paper and testnet Sandbox paths remain
unaffected and continue to never exercise this reconciliation logic.

#### Scenario: Mid-trade restart reconciles an open real position

- GIVEN the runner crashed or was restarted while a mainnet position was open
- WHEN the runner restarts with `--real`/`--mainnet-exec` and passes all mainnet gates
- THEN the runner queries the real exchange portfolio before resuming strategy logic
- AND the strategy's internal position state is reconciled to match the real
  exchange-reported position (quantity, side, average entry)

#### Scenario: Clean restart with no open position — reconciliation is a no-op

- GIVEN the runner restarts with `--real`/`--mainnet-exec` and no position is open
  on the real exchange
- WHEN the reconciliation step runs
- THEN the strategy's internal position state remains flat (no position) and no
  spurious reconciliation event is emitted

#### Scenario: Paper and testnet paths never exercise real reconciliation

- GIVEN a session started WITHOUT `--real`/`--mainnet-exec`
- WHEN the runner restarts
- THEN the real-portfolio reconciliation path is not invoked; the existing
  `_reconcile_paper_state` (paper) or its testnet-scoped equivalent behavior is
  unaffected

---

### Requirement: Gate Unit Tests Run in CI; Mainnet Smoke Never Auto-Executes

`backend_nautilus/tests/test_mainnet_execution_gate.py` (or equivalent) MUST run in
CI without network access and cover: environment-not-mainnet block, enabled-false
block, evidence-missing block, evidence-invalid block, dry-run-block,
enabled+live-allow (with mocked evidence + client), position-cap, kill-switch,
whitelist, and the HTTP-refusal contract. No test suite may perform a real mainnet
order submission; any test exercising the "all gates pass" path MUST mock the
exchange client and MUST NOT contact `fapi.binance.com`.

#### Scenario: Mainnet gate tests execute in CI without network

- GIVEN a CI environment with no mainnet keys set and no network access
- WHEN `pytest backend_nautilus/tests/test_mainnet_execution_gate.py` is run via
  `.venv-nautilus`
- THEN all gate unit tests pass and no network call is made

#### Scenario: No test suite ever submits a real mainnet order

- GIVEN the full CI test suite (including any mainnet gate/reconciliation tests)
- WHEN the suite runs
- THEN no test contacts `fapi.binance.com` or any live mainnet endpoint; all
  "gates pass" scenarios use mocked exchange clients

## Hard Constraints (Non-Negotiable)

1. **Fidelity inviolable**: `_submit_native_entry`/`_submit_native_exit` MUST remain
   unchanged. `assert_mainnet_safe` and the mainnet `ExecutionGate` are pre-submit
   guards only — no changes to signal, indicator, or strategy logic.
2. **Secrets never logged**: mainnet API keys MUST NOT appear in any log line or
   traceback, under any gate outcome (pass or fail).
3. **Tests require nautilus venv**: all `backend_nautilus/tests/` MUST be run via
   `.venv-nautilus`.
4. **Defaults guarantee zero orders**: `MAINNET_EXEC_ENABLED=false` and
   `MAINNET_EXEC_DRY_RUN=true` MUST hold when unset — no run may submit a real
   order without explicit, deliberate operator action on all five gates (env,
   enabled, evidence, gate-enabled+not-dry-run, RiskEngine backstop).
5. **HTTP cannot arm mainnet**: no FastAPI endpoint may accept a parameter that
   results in a mainnet-armed subprocess.

## Non-Goals

- Defining the exact N-session evidence threshold (operator sets; the gate only
  validates the artifact against a documented schema).
- Multi-symbol / multi-account mainnet execution.
- Native intrabar bracket exits on the mainnet live path (mainnet stays on the
  legacy bar-close exit heuristic, same as paper/testnet today).
- Signal, indicator, or backtest path changes.
