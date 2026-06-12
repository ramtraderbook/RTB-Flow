# Delta for nautilus-generator-screening

## ADDED Requirements

### Requirement: Pre-flight Cache Coverage Check

When `use_nautilus=true` is set on a Manual or Auto generator run, the route handler MUST verify Nautilus-native cache coverage for every day in `[date_from, date_to]` BEFORE spawning the subprocess worker. Coverage is determined by listing `data/nautilus_indicator_cache/btcusdt_precise/YYYY-MM-DD__*.pkl.gz` entries that match the expected cache key schema (date + symbol + code_hash + actor_plan_hash + execution_mode). If any day is missing or has no valid cache artifact, the route MUST return HTTP 400 with a JSON body containing `missing_dates` (list of uncovered dates) and `build_command` (the exact `build_cache_nautilus.py` invocation that would fill the gap). The route MUST NOT spawn the worker when coverage is incomplete.

#### Scenario: Full cache coverage — dispatch proceeds

- GIVEN `/api/generator/run` with `use_nautilus=true` and a date range fully covered by Nautilus-native cache
- WHEN the pre-flight check completes
- THEN the route returns HTTP 200 and dispatches the worker normally
- AND `SCREENING` metadata is preserved in the run

#### Scenario: Partial gap — route rejects with actionable 400

- GIVEN `/api/generator/run` with `use_nautilus=true` and `date_from=2026-03-01`, `date_to=2026-03-10`
- WHEN cache artifacts exist for 2026-03-01 through 2026-03-07 but are missing for 2026-03-08 through 2026-03-10
- THEN the route returns HTTP 400 with `missing_dates: ["2026-03-08", "2026-03-09", "2026-03-10"]`
- AND `build_command` contains the full `build_cache_nautilus.py` invocation covering the missing range
- AND no subprocess worker is spawned

#### Scenario: No cache at all — route rejects with actionable 400

- GIVEN `/api/generator/run-manual` with `use_nautilus=true` and a date range with zero Nautilus-native cache artifacts
- WHEN the pre-flight check runs
- THEN the route returns HTTP 400 with `missing_dates` listing every calendar day in the requested range
- AND `build_command` contains the full build invocation for the entire range
- AND no subprocess worker is spawned

#### Scenario: use_nautilus=false — pre-flight skipped, zero overhead

- GIVEN `/api/generator/run` with `use_nautilus=false` or absent
- WHEN the route handler processes the request
- THEN no cache coverage check is performed
- AND the legacy path executes identically to pre-change behavior

#### Scenario: LLM route — pre-flight not applicable at dispatch boundary

- GIVEN `/api/generator/llm/runs` with `use_nautilus=true`
- WHEN the route handler processes the request
- THEN no whole-range pre-flight check is performed (LLM iteration range is not known at dispatch)
- AND existing per-iteration hard-fail on missing cache is preserved

### Requirement: ScreenED Metadata Preserved on Covered Dispatch

When a dispatch passes the pre-flight coverage check and the worker runs to completion, the `result_class="SCREENING"` contract MUST remain inviolable. The pre-flight check MUST NOT alter, weaken, or bypass the SCREENING tag. Any regression in SCREENING semantics on a covered dispatch MUST be detected by tests.

#### Scenario: Covered dispatch produces SCREENING results

- GIVEN a dispatch that passed the pre-flight coverage check
- WHEN the Nautilus worker completes evaluation
- THEN every `FitnessResult` row carries `result_class="SCREENING"`
- AND no result is tagged with a class other than SCREENING

## MODIFIED Requirements

### Requirement: No Silent Fallback — Missing Cache Is a Hard Error

If the Nautilus-native cache is missing or incomplete for the requested date range, the system MUST prevent dispatch and MUST surface a clear, actionable error. The route handler MUST reject the request with HTTP 400 including `missing_dates` and `build_command`. If dispatch somehow proceeds despite missing cache, the worker MUST terminate with a descriptive error. The system MUST NOT silently fall back to the legacy engine or emit results under a different class.
(Previously: missing cache caused the worker to hard-fail mid-execution, but no pre-flight gate existed; the 400 was raised inside the worker subprocess after it had already been spawned)

#### Scenario: Missing cache → route rejects before worker spawn

- GIVEN no Nautilus-native cache for the requested date range
- WHEN the route handler runs the pre-flight check
- THEN HTTP 400 is returned with `missing_dates` and `build_command`
- AND no subprocess worker is spawned

#### Scenario: Worker hard-fail remains as defense-in-depth

- GIVEN a dispatch that bypassed the pre-flight (e.g., LLM per-iteration path)
- WHEN cache is missing at evaluation time
- THEN the worker hard-fails with `NAUTILUS_CACHE_MISSING` and surfaces the error to the caller
- AND no `FitnessResult` rows are written