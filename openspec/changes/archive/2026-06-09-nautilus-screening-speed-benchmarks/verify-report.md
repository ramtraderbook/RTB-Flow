# Verify Report: nautilus-screening-speed-benchmarks (SDD-2 PR2)

**Scope**: Phase 5 — benchmark harness + measured doc targets
**Branch**: `feat/nautilus-benchmark-harness` @ `a583ed8`
**Date**: 2026-06-09
**Verdict**: PASS WITH WARNINGS — 0 CRITICAL | 2 WARNING | 2 SUGGESTION

---

## Test Evidence

```
Command: C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
    -m pytest backend_nautilus/tests/test_benchmark_nautilus_cache.py -v

platform win32 -- Python 3.14.3, pytest-9.0.3
collected 4 items

test_benchmark_minimal_cell_report_structure   PASSED  [25%]
test_benchmark_multiday_stub_amortized_formula PASSED  [50%]
test_benchmark_skip_fresh_replay_omits_speedup PASSED  [75%]
test_benchmark_determinism_stub_passes         PASSED  [100%]

4 passed in 0.23s
```

---

## Acceptance Criteria Matrix

| # | Criterion | Status | Evidence |
|---|-----------|--------|----------|
| AC-1 | Harness exists & runs matrix | PASS | 535-line script; real numbers measured 2026-06-09 |
| AC-2 | Speedup vs fresh replay mechanism sound | PASS | subprocess.run + time.perf_counter; 8.2x is real (5.85s / 0.71s) |
| AC-3 | 4 report-structure tests, non-vacuous | PASS | All 4 GREEN, formula verified to 1e-9 tolerance |
| AC-4 | Doc targets real, 100x30d honest | PASS | "not yet measured"; code_hash + machine metadata present |
| AC-5 | Determinism re-run assertion | PASS | SHA-256 hash of metrics, two runs asserted equal |
| AC-6 | build_cache_nautilus.py import fix | PASS | 2 lines, local import in main(), no behavior change |
| AC-7 | No fidelity violation | PASS | time.perf_counter in _run_cell() only, not in indicator/decision path |

---

## Commit Cleanliness

| Check | Result |
|-------|--------|
| Conventional commit message | PASS — `feat(nautilus): benchmark harness + measured speed targets (SDD-2 PR2)` |
| No Co-Authored-By / AI attribution | PASS |
| Exactly PR2 files in commit | PASS — 5 files: benchmark_nautilus_cache.py, test_benchmark_nautilus_cache.py, NAUTILUS_BACKTESTER_USAGE.md, tasks.md, build_cache_nautilus.py |
| Unrelated modified docs excluded | PASS — MIGRACION_NAUTILUS.md, NAUTILUS_COMPLETION_PLAN.md, NAUTILUS_NATIVE_EXECUTION_ROADMAP.md are working-tree-only, NOT in a583ed8 |

---

## Task Completion (Phase 5)

- [x] 5.1 RED→GREEN: `test_benchmark_nautilus_cache.py` (4 tests, all PASS)
- [x] 5.2 GREEN: `scripts/benchmark_nautilus_cache.py` created
- [x] 5.3 MEASURE: real numbers in commit, code_hash-keyed (2026-06-09)
- [x] 5.4 UPDATE: `docs/NAUTILUS_BACKTESTER_USAGE.md` Screening Benchmark Playbook section updated

---

## Issues

### WARNINGS

**W1 — Harness is 535 lines vs 70-line design estimate (7x overrun)**
The design ADR noted ~70 lines for the benchmark script. Actual is 535. The overrun is fully accounted for: cache discovery with hash-key validation, contiguous-range finder, stale/fallback handling, markdown formatter, CLI argument parser, JSON output, subprocess speedup cell, determinism block, and venv guard. The estimate was an undercount; functionality is correct and structure is clean. Flag for PR reviewer attention — not a blocker.

**W2 — NAUTILUS_ROOT hardcoded as `C:/Users/ramir/Desktop/RTB-Flow-nautilus`**
Line 41 of `scripts/benchmark_nautilus_cache.py` hardcodes the machine-specific Nautilus venv path. Consistent with project convention (CLAUDE.md uses this path throughout), but will break on any other machine. Low risk for a single-developer project; flagged for awareness.

### SUGGESTIONS

**S1 — Redundant local import in build_cache_nautilus.py main()**
Module-level import of `resolve_nautilus_cache_context` exists at line 108. The added local import in main() is defensive (guards against a try/except at module-level silently failing). Safe, slightly redundant.

**S2 — Test stub uses plain YYYY-MM-DD.pkl.gz filenames**
`_make_fake_cache` creates plain-name files. Production uses hash-keyed format. The harness handles this via its plain-discovery fallback path. Consider a hash-keyed stub test in a future iteration.

---

## ADR Compliance

| ADR | Description | Status |
|-----|-------------|--------|
| ADR-1 | Snapshot-outer loop | PASS (harness delegates to batch_evaluate_from_nautilus_cache) |
| ADR-2 | _store isolation per strategy | PASS (harness does not access internal registry) |
| ADR-3 | No reset_daily call | PASS |
| ADR-4 | Viability gate N=100 passed | PASS (amortized=0.0047s/strat/day from PR1) |
| ADR-5 | Separate CLI file | PASS (benchmark_nautilus_cache.py distinct from run_batch/run_backtest) |

---

## Final Verdict

**PASS WITH WARNINGS**

All Phase 5 tasks checked, all 4 tests green, all 7 acceptance criteria met, commit is clean and contains exactly the PR2 files. The 2 WARNINGs (size deviation + hardcoded path) are pre-existing known deviations documented in apply-progress and do not block PR readiness.

**Next recommended**: `sdd-archive`
