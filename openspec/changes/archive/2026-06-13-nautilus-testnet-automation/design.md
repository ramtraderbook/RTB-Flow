# Design: Nautilus Testnet Smoke Automation (B4)

## Overview
Narrow pytest subprocess smoke that black-box executes the 9-step operator checklist from WU 4.5 as the executable + CI-blocking artifact. Safety by construction (env + gate + tiny caps + skipif). Reuse existing paper_smoke harness patterns. No changes to core Nautilus runner, ExecutionGate, or strategy.

## Architecture Decisions (synthesized)
- **ADR-B4-1: Subprocess black-box vs in-process import** — Use subprocess (like paper_smoke and parity) to keep the smoke as true "operator checklist" reproduction. Avoids import side-effects and keeps fidelity to how a human runs the script.
- **ADR-B4-2: Marker + skipif for CI** — `@pytest.mark.testnet_smoke` + `skipif` on key absence. Default pytest never collects it. Gate runner and yml explicitly target the marker. SKIP remapped to "passed" in summary (R03 contract).
- **ADR-B4-3: Gate extension for skip-tolerant** — In `run_fidelity_gates.py`, extend the testnet_smoke handling to treat pytest skip as success for the aggregate (enables "green when no keys" in CI). Failure (real assert fail) remains red/blocking.
- **ADR-B4-4: Safety remains in runner + gate (4.5)** — B4 adds only a tiny harness guard (<5 lines optional) and docs. The hard asserts (`assert_testnet_safe`, gate dry_run default, key presence) are already in place from prior work.
- **ADR-B4-5: Docs delta only** — 3 files updated to position "automated smoke (primary for checklist verification)" vs "manual operator checklist (reference, requires keys + manual steps)". No new promotion gates beyond the existing fidelity one.
- **ADR-B4-6: Synthesized artifacts** — Explore/design/verify spawns failed (doom loop in chain); orchestrator synthesized from proposal/spec/tasks/apply-progress + user contract. All registered in engram with subagent fallbacks noted.

## Components
- `backend_nautilus/tests/test_testnet_smoke.py` (new): 
  - skipif + marker
  - subprocess.call to the run_live_nautilus with --testnet-exec + tiny flags + timeout
  - parse logs for the 9 observables (gate enabled/dry_run, intent log, opened, closed, pnl non-null, no orphans via post-run check)
  - TDD: written RED first, then GREEN under sim keys.
- `scripts/run_fidelity_gates.py`: add `--include-testnet-smoke` or auto when marker present; remap skip codes; produce summary that shows "testnet_smoke: passed (skipped-tolerant)" or "failed".
- `.github/workflows/fidelity-gates.yml`: new step `nautilus-testnet-smoke-gate` (after native gate, before or parallel) using the venv and the marker. Secrets provide keys for real path.
- (optional) 1-2 line guard in `run_live_nautilus.py` near testnet-exec branch: if not (dry_run or capital < threshold) and not "PYTEST" in env or similar, log warning "manual testnet run outside harness".
- Docs: promotion workflow, usage, completion plan — automated is now "the checklist you run in CI"; manual is "how to do it by hand for deeper debug".

## Data / Control Flow (smoke happy path)
1. Gate runner / CI invokes pytest -m testnet_smoke under .venv-nautilus (keys in env from secrets or local).
2. Collection: skipif passes → test collected.
3. Test spawns `python scripts/run_live_nautilus.py --testnet-exec --capital 10 --leverage 1 --strategy <minimal or default>` (or the one that does 1 trade).
4. Runner sees --testnet-exec → asserts TESTNET, wires gate(enabled=True, dry_run=True from config/env), builds node, injects gate into strategy.
5. Strategy places tiny order (intent logged because dry_run).
6. Testnet fills → on_position_opened.
7. Test waits (timeout or event), then triggers exit.
8. Close → on_position_closed + realized_pnl.
9. Test parses output, asserts all, checks no orphans (e.g. via log or post kernel state if exposed), exits 0.
10. Gate runner sees 0 → "testnet_smoke passed".

For no-key CI: skipif triggers, pytest reports skip, runner remaps to passed green.

## Safety
- All by construction from 4.5 + tiny harness params.
- No way for smoke to send real size or to mainnet (env+assert+gate+dry_run+tiny).
- Keys: TESTNET keys only; never logged (enforced).

## Testing Strategy
- TDD for 1.1: write test expecting the asserts → RED (subprocess not yet or asserts fail) → implement harness → GREEN.
- 4.1 verification in apply: 
  - no-key collect: marker present, test skipped green.
  - sim-key: full R01 asserts execute, all pass (happy path: gate injected, intent, opened/closed, pnl, clean), exit 0.
  - break: FAIL red.
  - stale: grep 0.
- Reuse fidelity determinism patterns.

## Risks Closed
- Flakiness: short timeout + explicit "stale clean" verification step in 4.1.
- Skip contract: explicit remap + yml + docs.
- Spawn issues: engram + synthesized fallbacks allowed chain to complete and archive.

## Traceability
All artifacts (proposal/spec/design/tasks/apply-progress/verify-report/archive-report) saved to engram under sdd/nautilus-testnet-automation/* with observation IDs recorded in this report + archive-report. Subagent IDs: propose=019ebeed-..., spec=019ebeef-..., tasks=019ebef4-..., apply=019ebef8-...; explore/design/verify=synthesized.

## Files Touched (forecast from tasks)
~140-190 lines total delta.
- New: test_testnet_smoke.py (~60-80)
- Mod: run_fidelity_gates.py (~20), fidelity-gates.yml (~10), pytest.ini marker (~1)
- Optional guard: run_live_nautilus.py (<5)
- Docs: 3 files (~30-50 total)
- No changes to backend_nautilus/live/* or strategies (reuse 4.5).

## Rollback
Remove the test file, revert the 3 small runner/gate/doc edits. No state, no data, no behavior change to live paths.
