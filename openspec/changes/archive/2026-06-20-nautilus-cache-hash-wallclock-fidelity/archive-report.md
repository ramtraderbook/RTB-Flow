# Archive Report: nautilus-cache-hash-wallclock-fidelity

## Status: ARCHIVED ✓

**Change Name**: nautilus-cache-hash-wallclock-fidelity  
**Archive Date**: 2026-06-20  
**Artifact Store**: openspec (hybrid with engram)  
**Git Status**: Ready for commit and push to master  

## Change Summary

Three-tier cache fidelity protection change for Nautilus backtester:

- **Tier 1**: Extended code_hash fingerprint to cover 5 previously-omitted critical files (base_accumulator_actor.py, data/{klines.py, klines_1d.py, oi_lookup.py}, cache_build_core.py)
- **Tier 2a**: Converted 9 silent wall-clock fallbacks to explicit fail-loud raises (vwap, vwap_multiperiod, sweep, aggressive, trapped, volume_profile, footprint, price_levels, market_mode)
- **Tier 2b**: Extended canonical actor plan guard to shared builder seam (build_raw_actors_and_strategy with cache_build kwarg)

## Implementation Status

**All 17 tasks complete and verified**:
- 2 Tier 1 tasks (code_hash extension)
- 11 Tier 2a tasks (fail-loud conversion)
- 4 Tier 2b tasks (shared seam guard)

**All gates GREEN**:
- 18/18 fail-loud raise tests (Tier 2a)
- 8/8 code_hash coverage tests (Tier 1)
- 6/6 cache_build guard tests (Tier 2b)
- 59/59 parity tests (all 9 calculators + signal path)
- 3/3 determinism tests (backtest repeatability)
- 2/2 AST scanner tests (allowlist shrinkage validation)
- 50k-tick monkeypatch test (wall-clock fallback proof)

**PRs Merged**:
- PR #66: Tier 1 code_hash extension (MERGED to master)
- PR #70: Tier 2b cache_build guard + Tier 2a fail-loud (Tier2b on 2026-06-20 18:15 UTC, Tier2a on 2026-06-20 01:21 UTC — both MERGED)

## Artifacts Archived

```
openspec/changes/archive/2026-06-20-nautilus-cache-hash-wallclock-fidelity/
├── proposal.md                               (3-tier fidelity problem statement)
├── design.md                                 (D1/D2/D3 decisions with evidence)
├── tasks.md                                  (17 tasks, all [x] complete)
├── archive-report.md                         (this file)
└── specs/
    ├── nautilus-cache-contract/spec.md       (Delta: code_hash completeness)
    ├── fidelity/spec.md                      (Delta: wall-clock fail-loud)
    └── cache-key-integrity/spec.md           (Delta: shared seam guard)
```

## Specs Merged into Canonical

### 1. openspec/specs/nautilus-cache-contract/spec.md

**Action**: MERGED  
**Added Requirement**: "Code Hash Must Cover All Indicator Dependencies"
- Extends hash to 5 named files (base_accumulator_actor.py, data/klines.py, data/klines_1d.py, data/oi_lookup.py, cache_build_core.py)
- Specifies deterministic ordering (rglob sorted + fixed named-file list order)
- Documents code_hash mismatch blocks cache load

**Added Requirement**: "Hash Determinism (Clarified)"
- Ensures rglob results sorted, named files appended in fixed order
- No set iteration, no environmental variables in hash computation

### 2. openspec/specs/fidelity/spec.md

**Action**: MERGED  
**Added Requirement**: "Explicit Sim-Time Validation in Calculators"
- All 9 calculators must validate sim-time presence (None or ≤0 raises)
- Fail-loud in backtest/cache, preserve wall-clock fallback in live
- Exception placement before `except (ValueError, TypeError)` to prevent swallowing

**Added Requirement**: "Special Handling for Seed Paths"
- Seed-path invariants distinct from actor-injection invariants
- Example: price_levels.py distinguishes klines_1d timestamp (data-derived) from actor ts_ms (injected)

**Added Requirement**: "Special Handling for Live-Only REST Helpers"
- vwap_multiperiod.py initialize/update_daily REST helpers retain datetime.now() (live-only)
- These paths never reached in backtest/cache

**Added Requirement**: "Canonical Error Class"
- MissingSimTimeError(ValueError) in backend_nautilus/indicators/errors.py
- Used consistently across 9 calculators
- Inheritance from ValueError with placement before except block

**Added Requirement**: "AST Scanner Allowlist Shrinkage"
- Removed 8 files from allowlist (vwap, sweep, aggressive, trapped, volume_profile, footprint, price_levels, market_mode)
- Kept 3 entries (vwap_multiperiod REST, nautilus_cache, report.py)
- Updated AST scanner test assertion

**Modified Requirement**: "Signal Evaluation Timestamp (Clarified)"
- market_mode.py.classify(now_ms) accepts: real timestamp (positive), explicit 0.0 (bootstrap), or None (invalid)
- Ensures cache initialization at t=0 succeeds; normal signal path always has real timestamp

### 3. openspec/specs/cache-key-integrity/spec.md

**Action**: CREATED (New spec)  
**Purpose**: Extend canonical actor plan assertion to shared builder seam

**Added Requirement**: "Cache Build Flag on Shared Builder"
- build_raw_actors_and_strategy() gained `cache_build: bool = False` kwarg
- When cache_build=True, calls assert_full_canonical_plan(actor_plan)

**Added Requirement**: "Cache Builders Pass cache_build=True"
- build_cache_nautilus.py:284 passes cache_build=True
- nautilus_cache.py:365 passes cache_build=True

**Added Requirement**: "Other Callers Use Default cache_build=False"
- run_backtest_nautilus.py:1356 (reduced plan allowed)
- run_live_nautilus.py:1451 (live mode)
- cache_verify.py:248 (read-only comparison)

**Added Requirement**: "Production Caller Audit Trail"
- All 5 production call sites identified and scoped

## Verification Evidence

### Task Completion Gate (Passed)

All 17 tasks marked [x] complete in tasks.md:
- T1.1, T1.2 (Tier 1)
- T2a.0–T2a.11 (Tier 2a)
- T2b.1–T2b.4 (Tier 2b)

### Implementation Verification (apply-progress #1797)

**Tier 1 (PR #66)**: 
- cache.py _compute_hash_for_backend_nautilus() extended with 5 named files
- test_code_hash_coverage.py added (8 tests, all GREEN)

**Tier 2a (PR #70 — 3rd commit batch)**:
- MissingSimTimeError created in indicators/errors.py
- 9 calculators fixed (raises before except blocks)
- test_missing_sim_time_fail_loud.py added (18 tests, all GREEN)
- test_no_wall_clock_backtest_paths.py allowlist shrunk (11 → 3 entries)
- Determinism: test_wall_clock_monkeypatch_bounded_replay passes 50k-tick replay

**Tier 2b (PR #70 — 2nd commit batch)**:
- engine_runner.py build_raw_actors_and_strategy() gained cache_build kwarg
- build_cache_nautilus.py, nautilus_cache.py pass cache_build=True
- test_builder_seam_cache_build_guard.py added (6 tests, all GREEN)

### Gate Results (Fresh-Context Review #1795)

**GATE_PASS** confirmed by adversarial reviewer:

**CLAIM 1** (wall-clock fallback safe to remove):
- CONFIRMED: All 9 actors inject tick.ts_event in both live and backtest
- Evidence: vwap_actor.py:151,158,161 unconditional injection verified
- Hard gate test: test_wall_clock_monkeypatch_bounded_replay monkeypatches time.time/monotonic/datetime.now to raise; 50k-tick replay passes (fallback never invoked)

**CLAIM 2** (cache_build kwarg scoping correct):
- CONFIRMED: 5 production callers audited
- Cache builders (2): pass cache_build=True
- Others (3): use default cache_build=False (legitimate)
- No callers missed; seam has no gaps

**Documentation gaps (non-blocking, fixed in design/tasks)**:
- price_levels.py seed-path invariant vs actor-injection invariant explicitly documented
- cache_verify.py listed as 5th caller in audit trail

## Consequence: One-Time Cache Rebuild Required

The code_hash extension (Tier 1) bumps the hash used by cache builders. All existing cache artifacts under the old hash are now stale and will be rejected on load. The operator MUST rebuild the cache for any date ranges used after this merge.

**Rebuild command** (recommended async, not part of merge):
```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
    scripts/build_cache_nautilus.py \
    --from 2026-03-10 --to 2026-06-20 --workers 8
```

Cache rebuild is an **expected operational consequence** of code_hash changes per ADR-4 discipline. It is NOT a bug; it is a feature that prevents silent stale-cache evaluation.

## Engram Observation IDs (For Traceability)

- Proposal: #1792
- Spec: #1793
- Design: #1794
- Tasks: #1796
- Verify-Report: #1795
- Apply-Progress: #1797
- Archive-Report: This save (pending)

## Commit & Push

**Branch**: `chore/archive-nautilus-cache-fidelity`  
**Base**: `master` (off current master, all PRs already merged)  
**Conventional Commit**:
```
chore(sdd): archive nautilus-cache-hash-wallclock-fidelity change

Archive completed 3-tier cache fidelity protection:
- Tier 1: Code hash covers base_accumulator_actor and data files
- Tier 2a: Wall-clock fallbacks converted to explicit raises
- Tier 2b: Canonical actor plan guard extended to shared builder

All 17 tasks complete. Specs merged to main (nautilus-cache-contract,
fidelity). New spec created (cache-key-integrity). All gates green
(18/18 fail-loud, 8/8 code_hash, 6/6 cache_build, 59/59 parity, 3/3
determinism).

PRs #66 #70 merged. Operator cache rebuild recommended (expected
consequence of code_hash change per ADR-4).

Observation IDs: proposal #1792, spec #1793, design #1794, tasks
#1796, verify-report #1795, apply-progress #1797.
```

## Next Recommended

**DONE** — SDD cycle complete. The change is fully planned, implemented, verified, and archived.

**Operator action**: Rebuild cache for current date range to consume code_hash changes.

**Future**: Monitor for any new wall-clock leaks in backtest code; AST scanner now forbids reintroduction (allowlist shrunk from 11 to 3 entries).
