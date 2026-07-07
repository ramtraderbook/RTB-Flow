# Mainnet Execution Safety Specification

## Purpose

Fail-closed gates, reconciliation, and isolation guardrails for real-capital mainnet execution on Paso 8. Mainnet execution is disabled by default and requires explicit operator confirmation through a multi-gate chain: environment verification, config enable flag, sustained testnet evidence artifact, CLI-only arming, and reconciliation safety for mid-trade restarts. This spec defines the safety properties; see `execution` for the order submission and `paper-session-control` for HTTP endpoint refusal.

---

## Requirements

### Requirement: Real-Capital Block — Hard MAINNET Assertion Before Node Build

`assert_mainnet_safe(environment, evidence)` MUST be a pure, module-level function (importable and testable in CI without a full Nautilus install, mirroring `assert_testnet_safe`). It MUST proceed (return without exiting) ONLY when ALL of the following hold simultaneously:

1. `environment` resolves to LIVE/mainnet (not TESTNET, not None).
2. `MAINNET_EXEC_ENABLED=true` is set.
3. `evidence` — a recorded sustained-testnet evidence artifact — is present, readable, and validates against the documented schema/threshold.

If ANY of the three conditions is false, the process MUST hard-exit with `sys.exit(2)` before any `TradingNode` is instantiated. The error message MUST identify which gate(s) failed WITHOUT revealing API key values. This is the inverse of `assert_testnet_safe`: where the testnet guard fails closed on anything NOT testnet, this guard fails closed on anything NOT (mainnet AND enabled AND evidence-backed).

#### Scenario: Non-mainnet environment — hard exit, no node built

- GIVEN `--real`/`--mainnet-exec` is set but config resolves to TESTNET or an unresolved/None environment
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
- AND no sustained-testnet evidence artifact exists at the configured path, OR the artifact exists but fails schema/threshold validation
- WHEN the startup assertion runs
- THEN the process exits with code 2 before `TradingNode` is instantiated
- AND the error message identifies "evidence gate failed" without revealing key values

#### Scenario: Evidence session with mode != "testnet" is never counted

- GIVEN the evidence artifact's `sessions[]` list contains an entry with `"mode": "mainnet"`, `"mode": "backtest"`, or a missing `mode` key
- WHEN `validate_mainnet_evidence` evaluates that entry
- THEN the entry is skipped and never counted toward the net-positive-session total, even if its `net_pnl_usdt` is positive

#### Scenario: min_sessions <= 0 is a mis-configuration, never an auto-pass

- GIVEN `MAINNET_MIN_TESTNET_SESSIONS` resolves to `0` or a negative value
- WHEN `validate_mainnet_evidence` is called with that `min_sessions`
- THEN it returns `False` unconditionally — a non-positive threshold MUST NEVER be interpreted as "no requirement" / auto-pass

#### Scenario: Required count is at least 1 even when min_sessions is 1

- GIVEN `MAINNET_MIN_TESTNET_SESSIONS=1` and an evidence artifact with an empty `sessions[]` list
- WHEN `validate_mainnet_evidence` runs
- THEN it returns `False` (an empty list can never satisfy `>= max(min_sessions, 1)`)

#### Scenario: All three gates satisfied — assertion passes

- GIVEN environment resolves to mainnet, `MAINNET_EXEC_ENABLED=true`, and a valid evidence artifact is present
- WHEN the startup assertion runs
- THEN `assert_mainnet_safe` returns normally and `TradingNode` build proceeds (subject to the remaining ExecutionGate/RiskEngine gates below)

#### Scenario: API keys absent from all log output

- GIVEN any run of `assert_mainnet_safe` or the mainnet client-build path (success or failure)
- WHEN any log line, exception traceback, or stdout output is captured
- THEN no string matching `BINANCE_API_KEY` or `BINANCE_API_SECRET` values appears

---

### Requirement: MAINNET_* Env Vars Are Strictly Separate From TESTNET_*

The system MUST define `MAINNET_EXEC_ENABLED`, `MAINNET_EXEC_DRY_RUN`, `MAINNET_MAX_POSITION_USDT`, `MAINNET_MAX_DAILY_LOSS_USDT`, and `MAINNET_MAX_LEVERAGE` as env vars fully independent of their `TESTNET_*` counterparts. No code path MAY read a `TESTNET_*` var to populate a mainnet config field, or vice versa. There MUST be no shared fallback/default resolution between the two namespace families. `MAINNET_EXEC_ENABLED` and `MAINNET_EXEC_DRY_RUN` MUST each default to values that guarantee zero orders when unset: `MAINNET_EXEC_ENABLED` defaults `false`, `MAINNET_EXEC_DRY_RUN` defaults `true`.

#### Scenario: Testnet var cannot arm mainnet

- GIVEN `TESTNET_EXEC_ENABLED=true` is set and `MAINNET_EXEC_ENABLED` is unset
- WHEN the mainnet config resolves its `enabled` field
- THEN the mainnet path reads `false` (its own default) — the testnet value is NEVER consulted as a fallback

#### Scenario: Mainnet var cannot arm testnet

- GIVEN `MAINNET_EXEC_ENABLED=true` is set and `TESTNET_EXEC_ENABLED` is unset
- WHEN the testnet config resolves its `enabled` field
- THEN the testnet path reads `false` (its own default) — the mainnet value is NEVER consulted as a fallback

#### Scenario: Defaults guarantee zero orders

- GIVEN a fresh environment with none of the `MAINNET_*` vars set
- WHEN the mainnet execution config is loaded
- THEN `enabled=false` and `dry_run=true` are the resolved values

---

### Requirement: Mainnet ExecutionGate Enforces Tighter Risk Caps

The mainnet execution path MUST use an `ExecutionGate` (or a mainnet-specialized variant reusing the same `allow_entry`/`allow_exit` check-order contract as the testnet gate) configured with `MAINNET_MAX_POSITION_USDT`, `MAINNET_MAX_DAILY_LOSS_USDT`, and `MAINNET_MAX_LEVERAGE`. These caps MUST default to values strictly tighter than (less than or equal to) the testnet defaults (`max_position_usdt=500`, `max_daily_loss_usdt=50`, `max_leverage=5`), reflecting real-capital risk tolerance. The gate MUST default `enabled=False`, `dry_run=True` regardless of any testnet gate state. A daily-loss breach MUST latch the kill switch for the mainnet session identically to the testnet gate's behavior (`allow_exit` remains available to flatten).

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

- GIVEN `MAINNET_MAX_DAILY_LOSS_USDT` cap and session cumulative loss reaches or exceeds it
- WHEN the gate checks the daily loss state
- THEN `enabled` is set to `False` for the remainder of the session
- AND subsequent entry calls are blocked with reason "kill_switch_triggered"
- AND `allow_exit` still permits flattening the open position

---

### Requirement: Nautilus RiskEngine Backstop Configured for Mainnet

When mainnet execution is armed, `LiveRiskEngineConfig` MUST set `max_order_submit_rate` and `max_notional_per_order` caps sized for mainnet risk tolerance (independent values from the testnet `LiveRiskEngineConfig`). `bypass` MUST NEVER be `True`.

#### Scenario: Mainnet RiskEngine has independent caps; bypass is False

- GIVEN a `TradingNode` built with `--real`/`--mainnet-exec`
- WHEN the `LiveRiskEngineConfig` is inspected
- THEN `max_order_submit_rate` is set
- AND `max_notional_per_order` contains at least `{"BTCUSDT-PERP.BINANCE": <mainnet cap USDT>}`
- AND `bypass` is `False`
- AND these values are configured independently of any testnet `LiveRiskEngineConfig`

---

### Requirement: Mainnet Arming Is CLI-Only With Explicit Operator Confirmation

Arming mainnet execution (setting `MAINNET_EXEC_ENABLED=true` and/or launching with `--real`/`--mainnet-exec` and `dry_run=false`) MUST be reachable ONLY via a local CLI invocation of `run_live_nautilus.py` combined with the operator-set environment variables. No HTTP endpoint MAY accept a request parameter, body field, or query string value that arms mainnet mode, sets `MAINNET_EXEC_ENABLED`, or flips mainnet `dry_run` to `false`. Any HTTP request attempting to select a mainnet mode MUST be refused before any subprocess is spawned.

#### Scenario: HTTP request cannot arm mainnet

- GIVEN a client POSTs `/api/nautilus/live/start` with `{"mode": "real"}` or `{"mode": "mainnet"}` (or any equivalent field requesting mainnet execution)
- WHEN the request is processed
- THEN the backend refuses with HTTP 400/403 (mode not permitted over HTTP)
- AND no subprocess is spawned with mainnet flags

#### Scenario: CLI + env is the only arming path

- GIVEN an operator runs `run_live_nautilus.py --real --mainnet-exec` locally with `MAINNET_EXEC_ENABLED=true`, `MAINNET_EXEC_DRY_RUN=false`, and a valid evidence artifact
- WHEN the process starts
- THEN mainnet arming proceeds through `assert_mainnet_safe` and the gate chain
- AND no HTTP-originated code path could have produced the same effect

---

### Requirement: Real Position Reconciliation On Restart Is Fail-Closed (Refuse-To-Arm)

On a mainnet-armed restart, the runner attempts a best-effort read of the real exchange portfolio (`_read_real_portfolio_position`, via `node.portfolio`) BEFORE `node.run()` is called. Because Nautilus's venue/account reconciliation only populates `node.portfolio` from the real exchange AFTER `node.run()` starts the engine and connects, this pre-run read is NOT a trustworthy signal of the true venue state — it may report "flat" even when a real position is genuinely open. Given that limitation, `_reconcile_real_state` (the mainnet sibling of `_reconcile_paper_state`) MUST NEVER auto-resume and MUST NEVER auto-flatten a real position based on that unreliable read. Instead it MUST refuse to arm (raise `RealReconciliationRefusedError`) whenever the startup state is anything other than a genuinely clean fresh start:

1. No persisted position AND the pre-run portfolio read reports flat: fresh start — the only case that proceeds automatically to strategy signal evaluation.
2. ANY persisted open position exists (regardless of what the unreliable pre-run portfolio read reports): mid-trade mainnet restart — REFUSE TO ARM.
3. No persisted position, but the pre-run portfolio read reports an open position (anomaly given the read's documented pre-run limitation): REFUSE TO ARM — never silently adopted as authoritative.

On refusal, the runner MUST (in order, before any `node.run()` call): log a CRITICAL/loud WARNING identifying the refusal reason; persist a best-effort diagnostic snapshot to the session's snapshot file (at minimum `{"status": "reconciliation_refused", "reason": ..., "persisted_position": ..., "portfolio": "OPEN"|"FLAT", "mode": "mainnet"}`) so the cockpit has observability into why the node did not arm; and hard-exit with `sys.exit(2)`. This path MUST be exercised only when `--real`/`--mainnet-exec` is active; the paper and testnet Sandbox paths remain unaffected and continue to use their existing (non-fail-closed) reconciliation behavior.

**Non-goal / Step-5 follow-up**: a trustworthy real mid-trade RESUME — i.e. reconciling the strategy's internal state to match a genuinely confirmed real open position, via a POST-`node.run()` venue reconciliation read (once Nautilus has actually connected and reconciled the account) — is explicitly OUT OF SCOPE for this change. It is deferred to a documented Step-5 follow-up. Until that follow-up ships, any real mid-trade restart requires manual operator intervention (flatten/verify on the exchange, or start a fresh session).

#### Scenario: Fresh start with no persisted position and a flat pre-run read — arms automatically

- GIVEN the runner restarts with `--real`/`--mainnet-exec`, no position is persisted from a prior session, and the pre-run portfolio read reports flat
- WHEN the reconciliation step runs
- THEN the strategy's internal position state remains flat, no `RealReconciliationRefusedError` is raised, and `node.run()` proceeds

#### Scenario: Any persisted open position on restart — refuse to arm

- GIVEN the runner crashed or was restarted while a mainnet position was persisted as open (regardless of what the pre-run portfolio read reports: flat, matching, or mismatched)
- WHEN the runner restarts with `--real`/`--mainnet-exec` and passes all mainnet gates
- THEN `_reconcile_real_state` raises `RealReconciliationRefusedError` BEFORE `node.run()` is called
- AND a diagnostic snapshot with `status: "reconciliation_refused"` is written to the session's snapshot file
- AND the process hard-exits with `sys.exit(2)` — no strategy signal evaluation ever runs

#### Scenario: Portfolio-open anomaly with no persisted state — refuse to arm

- GIVEN no position is persisted from a prior session, but the pre-run portfolio read reports an open position
- WHEN the reconciliation step runs
- THEN `_reconcile_real_state` raises `RealReconciliationRefusedError` and the process hard-exits with `sys.exit(2)` before `node.run()` — the reported position is never silently adopted as authoritative

#### Scenario: Paper and testnet paths never exercise real reconciliation

- GIVEN a session started WITHOUT `--real`/`--mainnet-exec`
- WHEN the runner restarts
- THEN the real-portfolio reconciliation path is not invoked; the existing `_reconcile_paper_state` (paper) or its testnet-scoped equivalent behavior is unaffected

---

### Requirement: Mainnet Lane Requires A Dedicated `--session-id`

The mainnet lane MUST refuse to start when launched without `--session-id`. Without it, `_resolve_session_paths` would return the legacy singleton file paths shared with the default paper session, letting mainnet state, snapshot, and kill-switch files collide with paper's. This check MUST run before any client/`TradingNode` build.

#### Scenario: Mainnet without --session-id refuses to start

- GIVEN `--real`/`--mainnet-exec` is set and `--session-id` is omitted
- WHEN the runner starts
- THEN the process refuses to proceed (error identifying the missing `--session-id`) before any client or `TradingNode` is built

#### Scenario: Mainnet with --session-id isolates its files

- GIVEN `--real`/`--mainnet-exec` is set together with a unique `--session-id`
- WHEN the runner starts
- THEN state/snapshot/stop/flatten files are written under `logs/sessions/<session-id>/`, never the legacy singleton paths used by the default paper session

---

### Requirement: Gate Unit Tests Run in CI; Mainnet Smoke Never Auto-Executes

`backend_nautilus/tests/test_mainnet_execution_gate.py` (or equivalent) MUST run in CI without network access and cover: environment-not-mainnet block, enabled-false block, evidence-missing block, evidence-invalid block, dry-run-block, enabled+live-allow (with mocked evidence + client), position-cap, kill-switch, whitelist, and the HTTP-refusal contract. No test suite may perform a real mainnet order submission; any test exercising the "all gates pass" path MUST mock the exchange client and MUST NOT contact `fapi.binance.com`.

#### Scenario: Mainnet gate tests execute in CI without network

- GIVEN a CI environment with no mainnet keys set and no network access
- WHEN `pytest backend_nautilus/tests/test_mainnet_execution_gate.py` is run via `.venv-nautilus`
- THEN all gate unit tests pass and no network call is made

#### Scenario: No test suite ever submits a real mainnet order

- GIVEN the full CI test suite (including any mainnet gate/reconciliation tests)
- WHEN the suite runs
- THEN no test contacts `fapi.binance.com` or any live mainnet endpoint; all "gates pass" scenarios use mocked exchange clients

---

## Hard Constraints (Non-Negotiable)

1. **Fidelity inviolable**: `_submit_native_entry`/`_submit_native_exit` MUST remain unchanged. `assert_mainnet_safe` and the mainnet `ExecutionGate` are pre-submit guards only — no changes to signal, indicator, or strategy logic.
2. **Secrets never logged**: mainnet API keys MUST NOT appear in any log line or traceback, under any gate outcome (pass or fail).
3. **Tests require nautilus venv**: all `backend_nautilus/tests/` MUST be run via `.venv-nautilus`.
4. **Defaults guarantee zero orders**: `MAINNET_EXEC_ENABLED=false` and `MAINNET_EXEC_DRY_RUN=true` MUST hold when unset — no run may submit a real order without explicit, deliberate operator action on all five gates (env, enabled, evidence, gate-enabled+not-dry-run, RiskEngine backstop).
5. **HTTP cannot arm mainnet**: no FastAPI endpoint may accept a parameter that results in a mainnet-armed subprocess.

## Non-Goals

- Defining the exact N-session evidence threshold (operator sets; the gate only validates the artifact against a documented schema).
- Multi-symbol / multi-account mainnet execution.
- Native intrabar bracket exits on the mainnet live path (mainnet stays on the legacy bar-close exit heuristic, same as paper/testnet today).
- Signal, indicator, or backtest path changes.
