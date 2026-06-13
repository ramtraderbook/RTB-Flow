# Proposal: Nautilus Testnet Smoke Automation (B4)

## Intent
Automate the 9-step operator checklist from WU 4.5 (testnet-execution-readiness) as a narrow, deterministic pytest subprocess smoke test. Make the smoke the executable checklist + CI gate (R03). Preserve safety invariants (R02: TESTNET-only, dry_run/tiny-caps). Reuse paper_smoke patterns. No changes to core runner or ExecutionGate. Single PR, low workload (~140-190 lines).

## Scope (Narrow)
**In (B4):** 
- pytest subprocess harness asserting the 9 observables from the manual checklist (gate injection enabled=True/dry_run=True, submission/intent logged, on_position_opened, on_position_closed with realized_pnl non-null, no orphans, safety).
- `@pytest.mark.testnet_smoke` + skipif no keys.
- Extend fidelity_gates.py + fidelity-gates.yml for the new marker (skip-tolerant = green).
- Minimal docs delta distinguishing "automated smoke (primary, CI)" vs "manual operator checklist (reference, keys required)".
- (Optional) <5-line guard in runner for accidental real $.

**Out:** 
- Changes to ExecutionGate, YAMLSignalStrategy, Nautilus core wiring (already done in 4.5).
- Full E2E in this PR (smoke is subprocess black-box of the 9 steps; happy path only under sim keys).
- Real capital, mainnet, live promotion docs.

## Approach
1. New test `backend_nautilus/tests/test_testnet_smoke.py` (or extend existing): subprocess to `scripts/run_live_nautilus.py --testnet-exec --capital 10 --leverage 1` (tiny), with timeout, capture logs/stdout, assert on observables (R01).
2. Decorate with `@pytest.mark.testnet_smoke` and `skipif(not os.getenv("BINANCE_FUTURES_TESTNET_API_KEY"), ...)` so default pytest skips it; explicit `-m testnet_smoke` or the gate runner collects.
3. In `scripts/run_fidelity_gates.py`, add support for the marker: run with `-m testnet_smoke --tb=line`, treat SKIP as PASS for the gate summary (R03: "green on clean skip when no keys").
4. Add step in `.github/workflows/fidelity-gates.yml` (or equivalent) `nautilus-testnet-smoke-gate` that runs under `.venv-nautilus` the marker (with keys from secrets when present).
5. Update 3 docs files (NAUTILUS_BACKTESTER_USAGE.md, NAUTILUS_COMPLETION_PLAN.md, STRATEGY_PROMOTION_WORKFLOW.md) per tasks.
6. (1.2) Optional quick guard in runner: if testnet-exec and not (dry_run or tiny capital) and not in CI harness, warn or block.

## Assumptions (from question round)
- The 9-step checklist observables are stable and sufficient for "smoke" (connect, submit intent, fill open, close with pnl, clean exit).
- Subprocess + log scraping is acceptable (same pattern as paper_smoke and parity harnesses).
- CI will have the TESTNET keys as secrets for the gate job; when absent, the step reports green (skip) per R03.
- No real money risk: enforced by env (TESTNET), gate defaults (dry_run), tiny caps in smoke, and hard asserts in runner.
- B4 is the automation of the *checklist*, not new safety logic (safety from 4.5).

## Risks & Mitigations
- Flakiness of live testnet smoke: mitigated by short timeout (e.g. 120s), explicit "stale clean" check in verify (grep for orphans), and guard.
- Key leak in logs: keys never logged (enforced in 4.5 + smoke asserts no key strings).
- Skip=green contract: explicit in gate extension + yml + documented.
- Spawn failures in SDD chain: fallbacks registered in engram (explore/design/verify synthesized by orchestrator).

## Success Criteria
- R01: smoke asserts the 9 observables on happy path (sim keys).
- R02: TESTNET + dry_run + tiny-caps invariants hold; impossible to hit mainnet/real $ from this test.
- R03: CI gate blocks on failure (break test → red), green on clean skip (no keys).
- 8/8 tasks completed, apply TDD RED/GREEN evidence, verify 4.1 PASS.
- Docs updated to make automated the primary, manual as reference.
- Single PR, <400 lines, no core changes.

## Rollback
Revert PR. Smoke test and marker are additive. Gate yml step removable. Docs deltas are additive clarifications.

## Sub-Agent Trace (for archive)
- propose: 019ebeed-...
- spec: 019ebeef-...
- tasks: 019ebef4-...
- apply: 019ebef8-...
- explore/design/verify: synthesized (spawn doom loops → registered fallbacks, chain completed via engram)
- apply FINAL + 'sdd-apply result' engram
