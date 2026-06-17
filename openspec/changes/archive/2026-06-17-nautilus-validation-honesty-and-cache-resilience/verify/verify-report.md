# Verification Report: nautilus-validation-honesty-and-cache-resilience

**Date:** 2026-06-17
**HEAD:** 7933400 (master — all slices merged via PRs #30–#34)
**Artifact store:** HYBRID
**Verdict:** PASS WITH WARNINGS
**CRITICAL:** 0 | **WARNING:** 1 | **SUGGESTION:** 2

---

## Test Evidence

### New tests introduced by this change

| Test file | Collected | Result |
|---|---|---|
| test_code_hash_expansion.py | 4 | 4 PASS |
| test_cache_chunk_skip.py | 3 | 3 PASS |
| test_exit_code_honesty.py | 3 | 3 PASS |
| test_cache_range_driver.py | 5 | 5 PASS |
| test_fitness_result_class.py | 5 | 5 PASS |
| test_classify_result_demotion.py | 10 | 10 PASS |
| test_native_exit_timing_probe.py | 3 | 3 PASS |
| test_warmup_boundary_fidelity.py | 2 | 2 SKIP (intentional — documented #1718) |

### Regression tests

| Test file | Result |
|---|---|
| test_cache_contract.py | 18/18 PASS |
| test_cache_key_integrity.py | 6/6 PASS |
| test_determinism_nautilus_fill.py | 2/2 PASS |
| test_native_metrics_no_experimental.py | PASS |
| test_report_text_no_experimental.py | PASS |

### Pre-existing failures (NOT introduced by this change)

| Test | Root cause |
|---|---|
| test_execution_metadata_failed_gates_hard_reject | Stale mock fixture missing `generated_at_utc` → gate_status='untested' not 'failed' |
| test_execution_metadata_passed_gates_no_warning | Same stale fixture issue → gate_status='untested' not 'passed' |

---

## Spec Compliance Matrix

| ID | Requirement | Verdict | Evidence |
|---|---|---|---|
| code_hash delta | bar_snapshot_actor.py + engine_runner.py + adapter.py included in hash | SATISFIED | cache.py:140-145; test_code_hash_expansion.py 4/4 GREEN |
| CR-1 | Chunk-skip via `resolve_nautilus_cache_context()` BEFORE engine build | SATISFIED | build_cache_nautilus.py:119-177; test_cache_chunk_skip.py 3/3 GREEN |
| CR-2 | Range driver + atomic done-markers + skip marked ranges on relaunch | SATISFIED | build_cache_range_driver.py; test_cache_range_driver.py 5/5 GREEN |
| CR-3 | Verify gate blocks done-marker on failure | SATISFIED | `_run_verify_gate()` called before `os.replace(marker)`; test covers gate-fail scenario |
| CR-4 | cache_status.json heartbeat with required schema fields | SATISFIED | `_write_cache_status()` atomic write; test_cache_range_driver::test_cache_status_json_has_required_fields PASS |
| CR-5 | Sequential path exits 1 on chunk exception | SATISFIED | build_cache_nautilus.py chunk_failed + sys.exit(1); test_exit_code_honesty.py 3/3 GREEN |
| RH-1 | `_classify_result` demotes to EXPERIMENTAL when days_missing or max_ticks>0 | SATISFIED | _classify_result() lines 364–367; test_classify_result_demotion.py 10/10 GREEN |
| RH-2 | RESULT_COMPAT constant; no consumer treats COMPAT as VALIDATED | SATISFIED | RESULT_COMPAT defined at line 53; compat branch returns it; grep across backend/scripts/frontend confirms zero production code checks `result_class=="VALIDATED"`; frontend shows COMPAT in amber with warning banner |
| RH-3 (WS-B.7) | Warmup-boundary fidelity pytest MUST pass | DEFERRED-INTENTIONAL | test_warmup_boundary_fidelity.py `@pytest.mark.skip`; full-replay approach intractable (>30 min/3 days); klines disk seeding makes indicators poor discriminators; follow-up plan documented in engram #1718 |
| NET-1 | `_current_position` not cleared until on_position_closed fires | ADDRESSED-BY-DECISION | Probe proves on_position_closed is ASYNC in BacktestEngine — Path A would cause duplicate exit; current inline-clear is CORRECT; ADR-0008 |
| NET-2 | Compat path bit-exact before/after | ADDRESSED-BY-DECISION | Zero code changes to yaml_signal_strategy.py; compat path unchanged by definition |
| NET-3 | parity/determinism suites GREEN before and after | SATISFIED | test_determinism_nautilus_fill.py 2/2 GREEN; S1-F1 + S2-E1 gate runs confirmed in apply-progress |

---

## Issues

### WARNING — W1: RH-3 / WS-B.7 warmup-boundary fidelity test is skipped

**Spec says MUST.** The test exists (`test_warmup_boundary_fidelity.py`) but is `@pytest.mark.skip`.
Two calibration attempts timed out (3-day build >30 min wall time). Additionally, warmup-dependent
indicators (`volume_*_percentile`, `vwap_weekly`) are seeded from disk klines during `on_start`,
making them poor discriminators of genuine warmup-replay continuity failures.

The deferral is evidence-backed and documented in engram #1718 with a viable follow-up path
(synthetic aggTrades dataset so 2-chunk build completes in seconds). Not blocking archive, but
a follow-up change is required to close this spec gap.

### SUGGESTION — S1: Pre-existing stale fixture failures in test_run_backtest_nautilus.py

Two tests fail on master due to mock gate-summary fixtures lacking `generated_at_utc`. These
predate this change and should be fixed in a cleanup pass:
- `test_execution_metadata_failed_gates_hard_reject`
- `test_execution_metadata_passed_gates_no_warning`

### SUGGESTION — S2: Live-mode gap (NET-1) — Path C deferred to Paso 8

The theoretical live TradingNode timing gap (position cleared before fill confirmed) is documented
in ADR-0008 and cannot be addressed without a separate design (Path C: pending-fill set). This is
appropriate deferral; the current code is correct for BacktestEngine and paper trading.

---

## Task Completion

41 tasks total. All checked per apply-progress (#1716). S3-B* implementation tasks intentionally
left unchecked (probe gate fired; non-implementation is the correct resolution).

---

## Final Verdict: PASS WITH WARNINGS

All delivered requirements are satisfied with passing tests. One intentional, documented deferral
(RH-3/WS-B.7) is classified as WARNING. Two pre-existing non-blocking issues remain as suggestions.

**next_recommended: sdd-archive**
