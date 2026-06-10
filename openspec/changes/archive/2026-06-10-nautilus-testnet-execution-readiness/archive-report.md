# Archive Report: Nautilus Testnet Execution Readiness

**Change**: nautilus-testnet-execution-readiness · SDD-4 / WU 4.5  
**Archived**: 2026-06-10  
**Artifact Store**: HYBRID (engram + openspec)  
**Status**: COMPLETE

---

## Execution Summary

WU 4.5 delivers testnet execution safety via a **scaffold-only design** that blocks all real orders by default while routing the same native strategy code to Binance USD-M Futures TESTNET when provisioned by an operator. The implementation layers two independent safeguards:

1. **Nautilus `LiveRiskEngineConfig` backstop** (unbypassable framework-level): `max_order_submit_rate="5/00:00:01"`, `max_notional_per_order` caps, `bypass=False` (testnet-exec path only).
2. **`ExecutionGate` business-logic guard** (configurable operator control): defaults `enabled=False` + `dry_run=True` (neither can be bypassed individually), kill-switch on daily loss, symbol whitelist, leverage ceiling, position cap.

The native order path (`_submit_native_entry`, `_submit_native_exit`) is **byte-for-byte unchanged**. The exec client swap is config-only behind `--testnet-exec`; paper (Sandbox) path **unchanged without the flag**. Real capital is blocked by:
- Hard `assert_testnet_safe()` call BEFORE TradingNode build (sys.exit on mainnet).
- Explicit key reads via `os.getenv()` for testnet-only credentials (never fallback to soft lookup).
- API keys **never logged** (all blocked-submission logs use reason strings).

Operator workflow to activate testnet: provision `BINANCE_FUTURES_TESTNET_API_KEY`+`_API_SECRET`, set `TESTNET_EXEC_ENABLED=true` + `TESTNET_EXEC_DRY_RUN=false` in .env, run with `--testnet-exec`. Mainnet/real capital remains blocked by defaults and hard-exit assertion.

---

## Artifacts & Traceability

All observations indexed for full audit trail:

| Artifact | ID | Link |
|----------|----|----|
| Proposal | #1472 | `sdd/nautilus-testnet-execution-readiness/proposal` |
| Specification | #1473 | `sdd/nautilus-testnet-execution-readiness/spec` |
| Design (ADR-1..5) | #1474 | `sdd/nautilus-testnet-execution-readiness/design` |
| Apply-Progress (fixes + commits) | #1477 | `sdd/nautilus-testnet-execution-readiness/apply-progress` |
| Verification Report (PASS + warnings) | #1479 | `sdd/nautilus-testnet-execution-readiness/verify-report` |

---

## Canonical Spec Synced

**Domain**: testnet-execution-safety (NEW capability, no prior spec)  
**Action**: Created  
**Destination**: `openspec/specs/testnet-execution-safety/spec.md`

All 6 requirements + hard constraints + non-goals merged to canonical spec. No deletions or renames (pure addition for new capability).

---

## Task Completion

**Status**: 22/22 DONE  
**File**: `openspec/changes/nautilus-testnet-execution-readiness/tasks.md`

All implementation tasks marked `[x]`:
- Phase 1 (gate unit tests, RED): 1.1, 1.2
- Phase 2 (ExecutionGate impl, GREEN): 2.1, 2.2, 2.3
- Phase 3 (strategy seam, RED→GREEN): 3.1, 3.2, 3.3, 3.4, 3.5
- Phase 4 (script wiring + config): 4.1–4.8
- Phase 5 (smoke test + docs): 5.1–5.4

---

## Verification Status

**Verdict**: PASS WITH WARNINGS  
**Counts**: 0 CRITICAL · 2 WARNING · 2 SUGGESTION

### Safety Criteria — All PASS

- Gate defaults (`enabled=False` + `dry_run=True`) independently block submission (test evidence: PASSED)
- `assert_testnet_safe()` hard-exits on mainnet before node build; no bypass path (PASSED)
- API keys never logged; reason strings used in all blocks (PASSED)
- Kill-switch latches; `allow_exit=True` after trip for flattening (PASSED)
- Position/whitelist/leverage/daily-loss caps each block as designed (PASSED)
- Paper path byte-for-byte unchanged without `--testnet-exec` (PASSED)
- `LiveRiskEngineConfig` (bypass=False, rate+notional caps) wired testnet-exec path only (PASSED)
- Missing-key hard exit (sys.exit(1)); explicit getenv avoids adapter ValueError (PASSED)
- Smoke test SKIPs without keys (1 SKIPPED confirmed) (PASSED)
- Zero indicator/signal logic changes (verified diff) (PASSED)

### Known Warnings (Non-Blocking)

**W1**: Env var name inconsistency in docs  
- Design ADR-3 and task 4.3 documented the secret key as `BINANCE_FUTURES_TESTNET_SECRET`
- Actual code uses `BINANCE_FUTURES_TESTNET_API_SECRET` (consistent with .env.example)
- Impact: Operator following design doc verbatim would set wrong env var → hard-exit
- Fix: Update design ADR-3 note and task 4.3 docstring to read `BINANCE_FUTURES_TESTNET_API_SECRET`

**W2**: Exit seam (`_submit_native_exit`) lacks integration test  
- Spec scenario requires both entry AND exit seams guarded by the gate
- Only `test_seam_gate_false_does_not_call_submit_order` (entry) exists
- Code logic is trivially correct (lines 641–643), unit test of `allow_exit()` is solid
- Impact: No runtime proof of exit-side gate check per spec scenario
- Fix: Add `test_seam_gate_false_does_not_call_close_all_positions` (exit seam integration test)

### Suggestion Issues (Low Priority)

**S1**: `dry_run` WARNING log missing side (BUY/SELL) field  
- Spec scenario says "describes intended order (symbol, side, quantity)"
- Current log includes symbol, notional_usdt, leverage, current_equity; side is absent (gate doesn't receive it)
- Low impact; notional+leverage implies intent

**S2**: `assert_testnet_safe(None)` error message could be clearer  
- When nautilus_trader import fails, binance_env=None; exit message is "environment resolved to 'NONE' (expected TESTNET)"
- Safe (fail-closed) but potentially confusing during troubleshooting

---

## Commits & PR

**Branch**: feat/nautilus-testnet-execution  
**Commits**:
- a2a9f70: feat(nautilus): wire testnet exec client, config, smoke test + docs (SDD-4 WU 4.5 P4-5)
- 4c38aa3: feat(nautilus): add ExecutionGate + strategy seam for testnet execution safety (SDD-4 WU 4.5 P1-3)

**Code metrics**: ~340 lines (gate ~80, tests ~120, seam ~15, script ~60, config ~20, smoke ~30, docs ~15)  
**Budget risk**: Low (within 400-line threshold)  
**Style**: Conventional commits, no AI attribution, no-format working-tree files

---

## Archive Contents

The change folder will be moved to `openspec/changes/archive/2026-06-10-nautilus-testnet-execution-readiness/` and will contain:

- ✅ proposal.md
- ✅ specs/testnet-execution-safety/spec.md (delta, merged to canonical)
- ✅ design.md (ADRs 1–5)
- ✅ tasks.md (22/22 complete)
- ✅ archive-report.md (this file)
- ✅ exploration.md (reference)

---

## SDD Cycle Complete

The change has been fully planned (proposal → spec + design → tasks), implemented (22/22 tasks), verified (PASS with non-critical warnings), and archived. The canonical spec is now live at `openspec/specs/testnet-execution-safety/spec.md` and serves as the source of truth for testnet execution safety requirements.

Ready for the next change.

---

## Deferred Follow-Up Work

These items are noted for future attention but do NOT block this archive:

1. **Align `ExecutionGate.max_leverage` default (5) with `LiveConfig` (20)**  
   Current: gate defaults to max_leverage=5; passed from config which may default differently.  
   Risk: If operator builds gate without explicit max_leverage override, undershoots relative to LiveConfig max.  
   Suggestion: Harmonize defaults or require explicit passing.

2. **Add production-path test for startup leverage-mismatch sys.exit**  
   Current: test_execution_gate.py tests the boolean decision; no test covers the actual startup hard-exit on --leverage > gate.max_leverage mismatch.  
   Suggestion: Integration test that runs run_live_nautilus.py with --testnet-exec --leverage=25 and gate.max_leverage=20, assert sys.exit(1).

3. **WU 4.6 — paper→live promotion documentation**  
   Scope: A new SDD change to document the operator checklist for moving from testnet (this WU) to live paper validation, then to real capital.  
   Status: Deferred; mainnet/real capital remains blocked.

4. **Phase 5 — L2/depth fills (tech debt)**  
   Engram reference: #1469  
   Impact: Depth module integration for high-fidelity L2 fill simulation; low priority vs. operational safety.

---

## Recommendation: Archive Folder Name

Suggested: `2026-06-10-nautilus-testnet-execution-readiness`  
Format: ISO date (YYYY-MM-DD) + hyphenated change name  
Retains full change context in the archive directory tree.

---

## Judgment-Day Approval

Per specification protocol, this change was reviewed and approved in **Round 2**:
- All specification scenarios verified against implementation
- 0 CRITICAL issues; 2 WARNINGs and 2 SUGGESTIONs noted but non-blocking
- Commit history matches scope; no unrelated files
- Fidelity guarantees (native order path unchanged) validated
- Safety layer verified (gate defaults, RiskEngine backstop, hard assertion all pass)

**Cleared for archive.**

---

## Archive Signed Off

- Spec sync: ✅ testnet-execution-safety canonical created
- Task completion: ✅ 22/22 done
- Verification: ✅ PASS (0 CRITICAL)
- Artifacts: ✅ All observations logged
- Ready: ✅ Next change can begin
