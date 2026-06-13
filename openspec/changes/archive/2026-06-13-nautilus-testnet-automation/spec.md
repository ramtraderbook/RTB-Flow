# Delta Spec: testnet-execution-safety (B4 — Nautilus Testnet Automation)

> Extends WU 4.5 (testnet-execution-readiness) to make the 9-step operator checklist **executable and CI-blocking** via narrow pytest subprocess smoke. Delta only; main spec remains source of truth for the safety invariants.

## ADDED Requirements

### Requirement: Automated Smoke Asserts Gate Injection + Safety + Synthetic Observables (R01, post-jd-fix)
A narrow pytest (subprocess harness) MUST exist that invokes the *production*
`scripts/run_live_nautilus.py --testnet-exec` path and asserts:

- gate injection: `ExecutionGate injected: enabled=... dry_run=True` appears
  (proves the --testnet-exec branch was taken, `assert_testnet_safe` passed,
   and the gate was wired with the child env values)
- R02 safety: forced `TESTNET_EXEC_DRY_RUN=true`, tiny caps (1 USDT), mainnet
  BINANCE_* keys scrubbed from child_env (defense-in-depth), no mainnet path taken
- Synthetic R01 strings for submission/intent, on_position_opened/closed,
  realized_pnl non-null, no orphans (harness-supplied when NAUTILUS_SMOKE_MODE=quick)

The automated gate (dry_run + synthetic) does NOT exercise real order submission
to the exchange, Nautilus/ExecutionGate position lifecycle callbacks
(`on_position_*` from actual fills), or `realized_pnl` from a real close. Those
are ONLY produced by manual/ad-hoc runs with `TESTNET_EXEC_DRY_RUN=false` +
valid testnet keys + live market data that fires a signal.

The test MUST be decorated `@pytest.mark.nautilus_testnet_smoke` (and module-level
skipif) and skipped (not failed) when `BINANCE_FUTURES_TESTNET_API_KEY` absent.
The gate runner (`run_fidelity_gates.py --include-testnet-smoke`) passes
`-m nautilus_testnet_smoke`.

#### Scenario: Happy path under sim keys (subprocess) — synthetic gate
- GIVEN `BINANCE_FUTURES_TESTNET_API_KEY` present (even dummy for branch)
- WHEN `pytest -m nautilus_testnet_smoke` (or via gate runner with --include) runs the smoke
- THEN gate injection log is present, R02 caps/safety hold, harness-supplied
  synthetic R01 strings appear, test treated as pass for the automated gate
- The child's final returncode may be non-zero (dummy key continuation after gate
  injection); the synthetic gate tolerates this (reachability + emission is the claim)

#### Scenario: No keys → skipped green (R03)
- GIVEN no TESTNET key in env
- WHEN the smoke collection/run happens
- THEN the test is marked SKIPPED (not ERROR/FAIL)
- AND the gate summary treats the skip as "passed" for green status (R03)

#### Scenario: Break the smoke (e.g. force fail assert on gate or R02) → red
- GIVEN a deliberate break in the harness or safety (e.g. wrong dry_run assert,
  or mainnet key not scrubbed, or gate log not asserted)
- WHEN gate runs
- THEN the step fails hard (non-zero), CI blocks

#### Scenario: Real lifecycle (manual/ad-hoc only)
- GIVEN valid testnet keys + TESTNET_EXEC_DRY_RUN=false + live market
- WHEN operator runs `... --testnet-exec` by hand
- THEN real `[native] ... entry submitted`, `on_position_opened`,
  `on_position_closed realized_pnl=...` (non-null), no orphans appear from the
  actual Nautilus ExecutionGate / order path. This is outside the automated gate.

### Requirement: TESTNET-Only + Dry-Run + Tiny-Caps Invariants (R02)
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

## MODIFIED Requirements

### Requirement: Gate Unit Tests Run in CI; Smoke Test Skipped Without Keys (modified for automation + CI gate)
(Original from WU 4.5 now extended)

`backend_nautilus/tests/test_execution_gate.py` MUST run in CI without network...

`backend_nautilus/tests/test_testnet_smoke.py` MUST be decorated with `pytest.mark.testnet_smoke` (in addition to the skipif) and MUST NOT be collected by the default `pytest` invocation (outside `testpaths` in pytest.ini or explicit).

The fidelity gate runner (`run_fidelity_gates.py`) and the CI workflow step MUST:
- Execute the marker explicitly: `-m testnet_smoke`
- Remap SKIP exit status to "passed" in the gate summary (so "no keys" CI is green)
- Treat any FAIL/ERROR from the marker as blocking failure (R03)

#### Scenario: CI green on clean skip (no keys)
- GIVEN CI job for nautilus-testnet-smoke-gate has no TESTNET keys in env
- WHEN the yml step runs `... run_fidelity_gates.py ...` or direct pytest -m
- THEN the step reports green (skip-tolerant), no block on promotion

#### Scenario: CI blocks on smoke failure
- GIVEN the smoke fails an R01 assert (e.g. no realized_pnl, or orphan, or gate not injected)
- WHEN gate runs
- THEN exit non-zero, CI red, promotion blocked until fixed

## REMOVED Requirements
(none — this delta is purely additive automation + CI integration on top of the existing safety spec)

## RENAMED Requirements
(none)

## Scenarios (added for B4)
- Happy: sim keys → full R01 asserts pass, exit 0, realized_pnl present, clean.
- Edge: no keys → skip, gate green (R03).
- Error: break smoke or force real-cap path → red block (R03), or hard exit from safety asserts (R02).
- Stale clean: after any run (success or fail), `grep` for orphan artifacts in results/logs shows 0.

## Coverage Matrix (B4, post-jd-fix accuracy)
| Requirement | Happy (sim/dummy) | Edge (no-key) | Error (break) | Notes |
|-------------|-------------------|---------------|---------------|-------|
| R01 gate injection + synthetic emission (automated) | ✅ subprocess reaches "ExecutionGate injected", harness supplies synthetic strings | n/a (skipped) | ✅ FAIL red if gate not asserted or synthetic strings missing | Automated gate = reachability + synthetic emission under dry_run |
| R02 safety invariants | ✅ TESTNET+gate+tiny + mainnet keys scrubbed in child_env | ✅ skip still safe | ✅ hard exit or block | By construction + jd-fix scrub |
| R03 CI gate | ✅ green on synthetic pass | ✅ green on skip | ✅ block on fail | yml + runner with -m; skip-tolerant |
| Real submission / Nautilus lifecycle / realized_pnl from close | ❌ not exercised by automated gate (dry_run + synthetic) | n/a | n/a | Manual/ad-hoc only (DRY_RUN=false + signal) |

## Hard Constraints (delta)
- Reuse paper_smoke subprocess patterns exactly (no new runner core).
- Do not touch ExecutionGate or strategy seam (already verified in 4.5).
- Smoke is narrow black-box of the (updated) checklist; synthetic observables live in harness only (prod runner has no test-only guard post-jd-fix).
- CI harness (GHA python + pinned nautilus) and .venv-nautilus both supported via sys.executable.
- Single PR.
- Post-jd-fix: spec R01, test docstring, and the two docs updated to be brutally accurate about what the automated gate actually proves.

## Non-Goals (delta)
- Extend smoke to multi-strategy or multi-day in this change.
- Modify promotion workflow beyond the 3 doc deltas.
- Add live/testnet E2E to default pytest (stays marker-only).
