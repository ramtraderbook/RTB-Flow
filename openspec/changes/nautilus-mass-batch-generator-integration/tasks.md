# Tasks: Nautilus Mass Batch / Generator Integration (B3 PR1)

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | 270–310 |
| 400-line budget risk | Low |
| Chained PRs recommended | No |
| Suggested split | Single PR |
| Delivery strategy | auto-forecast |

Decision needed before apply: No
Chained PRs recommended: No
Chain strategy: single-pr
400-line budget risk: Low

> **Actual diff**: ~536 changed lines (148 production, 388 tests, 9 docs). Slightly exceeds the 400-line budget due to test boilerplate for the route-level integration tests. Production code is compact and under budget. Consider splitting into two PRs (tests + impl) or accepting `size:exception`.

### Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | Pre-flight cache check + doc fix + tests | PR1 | Actual: ~536 lines; 148 production + 388 tests + 9 docs |

## Phase 1: RED — Write Failing Tests First

- [x] 1.1 `backend_nautilus/tests/test_cache_contract.py`: add `test_check_coverage_all_days_covered` — saves valid DayCache for 3 days via `CacheStorage`, calls `check_nautilus_cache_coverage()`, asserts `uncovered_dates` empty
- [x] 1.2 `backend_nautilus/tests/test_cache_contract.py`: add `test_check_coverage_partial_gap` — saves 2 of 3 days, asserts `uncovered_dates` contains the missing date
- [x] 1.3 `backend_nautilus/tests/test_cache_contract.py`: add `test_check_coverage_no_cache_at_all` — empty tmp_path, asserts all requested dates uncovered
- [x] 1.4 `backend_nautilus/tests/test_cache_contract.py`: add `test_check_coverage_stale_key_treated_as_uncovered` — saves cache with wrong `code_hash`, asserts date is uncovered (stale ≠ covered)
- [x] 1.5 `backend/tests/test_generator_nautilus_preflight.py`: create file with `test_auto_nautilus_400_on_partial_gap` — monkeypatched `check_nautilus_cache_coverage` returning uncovered dates, POST `/api/generator/run` with `use_nautilus=true`, asserts HTTP 400 with `missing_dates` + `build_command`
- [x] 1.6 `backend/tests/test_generator_nautilus_preflight.py`: add `test_auto_nautilus_200_on_full_coverage` — monkeypatched coverage returns empty, asserts HTTP 200, worker spawn call recorded
- [x] 1.7 `backend/tests/test_generator_nautilus_preflight.py`: add `test_manual_nautilus_400_on_gap` — same as 1.5 but via `POST /api/generator/run-manual`
- [x] 1.8 `backend/tests/test_generator_nautilus_preflight.py`: add `test_use_nautilus_false_skips_preflight` — `use_nautilus=false`, asserts no coverage helper called, legacy path works
- [x] 1.9 `backend/tests/test_generator_nautilus_preflight.py`: add `test_coverage_build_command_includes_missing_range` — verifies `build_command` in 400 response is `python scripts/build_cache_nautilus.py --from {first_missing} --to {last_missing}`
- [x] 1.10 `backend/tests/test_generator_nautilus_preflight.py`: add `test_screening_metadata_in_200_response` — when coverage passes, `config_json` includes `result_class=SCREENING` and `cache_source=nautilus_native`
- [x] 1.11 Run Phase 1 tests — `pytest backend_nautilus/tests/test_cache_contract.py backend/tests/test_generator_nautilus_preflight.py -q` — all FAIL (RED)

## Phase 2: GREEN — Implement Pre-flight Check

- [x] 2.1 `backend_nautilus/backtest/cache.py`: add `CacheCoverageReport` dataclass with fields `uncovered_dates`, `build_command`, `resolved_context`
- [x] 2.2 `backend_nautilus/backtest/cache.py`: add `check_nautilus_cache_coverage(date_from, date_to, symbol, cache_dir)` — iterates each calendar day in range, builds `CacheKey`, calls `storage.exists(key)`, returns `CacheCoverageReport`; stale keys count as uncovered
- [x] 2.3 `backend/api/generator_routes.py`: add `_ensure_nautilus_cache_coverage_or_400(date_from, date_to)` — calls `check_nautilus_cache_coverage`, raises `HTTPException(400, detail={...})` with the exact 400 shape from design.md when `uncovered_dates` non-empty
- [x] 2.4 `backend/api/generator_routes.py`: integrate pre-flight in `POST /run` — call `_ensure_nautilus_cache_coverage_or_400` after `_get_nautilus_venv_python()` and before DB `save_manual_run_config`; inject `result_class=SCREENING`, `cache_source=nautilus_native` into `config_json`
- [x] 2.5 `backend/api/generator_routes.py`: integrate pre-flight in `POST /run-manual` — same pattern: call after venv check, before DB write; inject SCREENING metadata into `config_json`
- [x] 2.6 Run Phase 2 tests — `pytest backend_nautilus/tests/test_cache_contract.py backend/tests/test_generator_nautilus_preflight.py -q` — all GREEN

## Phase 3: DOCS — Update Completion Plan

- [x] 3.1 `docs/NAUTILUS_COMPLETION_PLAN.md`: replace "Mass batch / Generator vía Nautilus cache — PENDING" row with "Mass batch / Generator vía Nautilus cache — DONE (Auto-mode mass batch via `nautilus_batch_worker`)" and cross-link to `docs/NAUTILUS_BACKTESTER_USAGE.md`
- [x] 3.2 `docs/NAUTILUS_COMPLETION_PLAN.md`: add deferred B3 follow-up rows for UI cache build (PR2), fresh-replay promotion (PR3), parallel batch eval (PR4)
- [x] 3.3 Verify doc accuracy — grep for "PENDING" in `NAUTILUS_COMPLETION_PLAN.md`; confirm no stale mass-batch marker remains

## Phase 4: VERIFY — Full Suite

- [x] 4.1 Run full test command: `pytest backend_nautilus/tests/test_cache_contract.py backend/tests/test_generator_nautilus_preflight.py -q`
- [x] 4.2 Confirm SCREENING metadata contract: `result_class=SCREENING` in 200 response, `no_fallback=true` in 400 response
- [x] 4.3 Confirm `use_nautilus=false` path untouched — legacy Auto/Manual dispatch unchanged
- [x] 4.4 Confirm LLM `/llm/runs` path unchanged — no pre-flight added (per spec: LLM exempt)

## Phase 5: REMEDIATION — B3 Correctness Fixes

- [x] 5.1 Fix auto Nautilus 400 leaking `_current_run_id` — move pre-flight call before `_current_run_id` assignment in `/run`
- [x] 5.2 Fix manual Nautilus pre-flight running after `save_manual_run_config` — move pre-flight before DB write in `/run-manual`
- [x] 5.3 Fix SCREENING metadata leaking into legacy manual path — restrict to `if body.use_nautilus:` block in `/run-manual`
- [x] 5.4 Fix ImportError silent no-op in `_ensure_nautilus_cache_coverage_or_400` — raise `NAUTILUS_ENGINE_UNAVAILABLE` 400
- [x] 5.5 Fix invalid date range (`date_from > date_to`) dispatching silently — add validation with `INVALID_DATE_RANGE` 400, wrap `CacheContractError`
- [x] 5.6 Strengthen tests: auto 400 resets `_current_run_id` (5a), manual 400 does not call `save_manual_run_config` (5b), SCREENING metadata in saved `config_json` (5c), legacy manual no SCREENING metadata (5d), ImportError returns 400 (5e), invalid date range returns 400 (5f)
- [x] 5.7 Run all tests — `pytest backend/tests/test_generator_nautilus_preflight.py backend/tests/generator/ backend_nautilus/tests/test_cache_contract.py -q` — 9/9 preflight, 21/21 legacy, 16/16 cache contract

## Out of Scope (PR2+)

- PR2: Nautilus cache build endpoint + Generator UI panel (~300 lines)
- PR3: Fresh replay promotion workflow (~150 lines)
- PR4: Parallel batch eval Capa 3 (~400 lines, deferred)
