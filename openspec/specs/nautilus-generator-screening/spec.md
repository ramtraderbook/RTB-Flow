# Nautilus Generator Screening Specification

> Capability: nautilus-generator-screening (NEW — no prior spec)
> WU: 3.6 (nautilus-generator-integration)
> Delivery: Manual mode IMPLEMENTED; Auto mode DEFERRED (HTTP 501); LLM unchanged

## Purpose

Generator Manual mode (`POST /api/generator/run-manual`) evaluates strategies through the Nautilus engine
(batch, cache-backed) behind a `use_nautilus` flag, always tagged `result_class="SCREENING"`.
The legacy engine is untouched and remains the default. Auto mode (`POST /api/generator/run`)
returns HTTP 501 ("not yet implemented") when `use_nautilus=true`; operators should use Manual mode
with `use_nautilus=true` for Nautilus-backed screening. LLM mode stays on the legacy path.

---

## Requirements

### Requirement: Dispatch on Flag — Manual Route (IMPLEMENTED)

`POST /api/generator/run-manual` MUST accept `use_nautilus: bool = False`. When `true`, the route
MUST dispatch to the Nautilus subprocess worker. When `false` (default) or absent, the route MUST
follow the legacy path with zero changes. LLM mode (`/api/generator/llm/runs`) MUST remain on the
legacy path unchanged.

#### Scenario: use_nautilus=true routes to Nautilus worker (Manual)

- GIVEN POST `/api/generator/run-manual` with `use_nautilus: true`
- WHEN the route handler processes the request
- THEN execution is dispatched to the Nautilus subprocess worker
- AND the legacy `worker_manual.py` path is NOT invoked

#### Scenario: use_nautilus absent or false routes to legacy (Manual)

- GIVEN POST `/api/generator/run-manual` with `use_nautilus` absent or `false`
- WHEN the route handler processes the request
- THEN the legacy code path executes byte-for-byte unchanged
- AND no Nautilus subprocess is spawned

#### Scenario: Auto mode deferred — HTTP 501 (DEFERRED)

- GIVEN POST `/api/generator/run` with `use_nautilus: true`
- WHEN the route handler processes the request
- THEN HTTP 501 "Not Implemented" is returned
- WITH message: "Nautilus screening for auto mode is not yet supported. Submit a single strategy YAML via POST /run-manual with use_nautilus=true."
- AND no strategy generation or worker execution occurs

---

### Requirement: venv Isolation — Worker Runs Under .venv-nautilus

The Nautilus subprocess worker MUST be invoked via the Python interpreter resolved from
`NAUTILUS_VENV_PATH` (env variable or config). This path MUST NEVER be hardcoded.
The main FastAPI process MUST NOT import any symbol from `backend_nautilus`. If
`NAUTILUS_VENV_PATH` is absent or points to a non-existent path, dispatch MUST fail with
a clear error surfaced to the UI.

#### Scenario: venv path from config; main process stays clean

- GIVEN `NAUTILUS_VENV_PATH` resolves to a valid `.venv-nautilus` interpreter
- WHEN the route handler dispatches to the Nautilus worker (Manual mode)
- THEN the subprocess uses that interpreter
- AND no `backend_nautilus` import occurs in the main FastAPI process

#### Scenario: venv path missing or invalid — clear error

- GIVEN `NAUTILUS_VENV_PATH` is absent or points to a non-existent executable
- WHEN Manual dispatch with `use_nautilus=true` is attempted
- THEN HTTP 400 "Bad Request" is returned before any DB write or subprocess spawn
- WITH error message identifying the misconfiguration
- AND no Nautilus subprocess is launched

---

### Requirement: Batch Evaluation and Metric-Key Parity

The worker MUST write all generated strategy dicts as named YAML files to a shared tmpdir,
call `batch_evaluate_from_nautilus_cache` once (single amortized load), adapt
`avg_duration` → `avg_duration_seconds` (and any other missing metric keys required by
`FitnessEvaluator`), run `FitnessEvaluator.evaluate()` per result, and write `FitnessResult`
rows to the DB.

#### Scenario: N strategies → N FitnessResults, correctly ranked

- GIVEN N generated strategy dicts (from Manual route) and a pre-built Nautilus cache for the requested range
- WHEN the worker runs to completion
- THEN N `FitnessResult` rows are written with valid ranking metrics from `FitnessEvaluator`
- AND `avg_duration_seconds` is populated (adapted from `avg_duration`)

---

### Requirement: SCREENING Tag — Fidelity Inviolable

Every `FitnessResult` produced by the Nautilus worker MUST carry `result_class="SCREENING"`.
No code path in this flow MAY emit a non-SCREENING class. The UI MUST display a visible
SCREENING indicator on these results and convey that finalists require a fresh
`run_backtest_nautilus.py` replay to be promotable.

#### Scenario: All results carry result_class="SCREENING"

- GIVEN a completed Nautilus generator run (Manual mode with `use_nautilus=true`)
- WHEN `FitnessResult` rows for this run are read from the DB
- THEN every row produced by this flow has `result_class="SCREENING"`

#### Scenario: UI shows SCREENING indicator and promotion note

- GIVEN results from a Manual `use_nautilus=true` run are displayed in the Generator UI
- WHEN the operator views the results panel
- THEN a SCREENING indicator is visible on each result
- AND a note communicates that finalists require fresh Nautilus replay before promotion

---

### Requirement: No Silent Fallback — Missing Cache Is a Hard Error

If the Nautilus-native cache is missing or incomplete for the requested date range, the worker
MUST terminate with a clear, descriptive error message surfaced to the UI. The worker MUST NOT
silently fall back to the legacy engine or emit results under a different class.

#### Scenario: Missing cache → descriptive error, no legacy results

- GIVEN no Nautilus-native cache exists for the requested date range
- WHEN the worker (Manual mode) attempts evaluation
- THEN the run fails and a descriptive error is visible in the Generator UI
- AND no `FitnessResult` rows produced by the legacy engine are written for this run

---

### Requirement: Legacy and LLM Modes Untouched

`use_nautilus=false` (default) on Manual MUST produce byte-for-byte identical results to the
pre-change Manual path. The LLM mode MUST remain on the legacy path, unchanged.
The Auto mode defers Nautilus support via HTTP 501 (see Requirement 1, Auto scenario).

#### Scenario: Legacy path byte-for-byte unchanged

- GIVEN `use_nautilus=false` (or absent) on any Manual generator run
- WHEN the run completes
- THEN behavior is identical to a pre-change run with the same configuration

---

### Requirement: DB result_class Column — Additive Migration

The generator results table MUST have a `result_class` column. If absent, an additive
migration MUST add it with no backfill. Existing rows MUST remain unaffected.

#### Scenario: Migration is additive; legacy rows intact

- GIVEN a DB where the `result_class` column was absent before migration
- WHEN the migration runs
- THEN the column is added
- AND all pre-existing rows retain their original data without modification

---

## Hard Constraints (Non-Negotiable)

1. **SCREENING inviolable**: no result from the Nautilus worker path may carry a class other than `SCREENING`.
2. **No silent fallback**: missing cache → hard error surfaced to UI. Never route to legacy engine.
3. **Legacy/LLM default**: `use_nautilus=false` is the default; legacy and LLM paths are byte-for-byte unchanged.
4. **venv isolation**: `backend_nautilus` MUST NOT be imported in the main FastAPI process.
5. **Secrets/paths from config**: `NAUTILUS_VENV_PATH` from env/config only; never hardcoded or logged.
6. **No signal/indicator changes**: this change touches routing (Manual mode), worker, DB, and UI only.
7. **Manual-only in WU 3.6**: Auto mode returns HTTP 501 (deferred); LLM mode stays legacy (deferred).

---

## Non-Goals (out of WU 3.6 scope)

- Auto mode Nautilus evaluation (deferred; see Requirement 1 Auto scenario for HTTP 501 behavior).
- LLM mode Nautilus evaluation (deferred to a future slice).
- Removing or replacing the legacy engine.
- Auto-building the Nautilus-native cache (operator prerequisite).
- Live/paper/testnet UI or execution changes.
- Changing `batch_evaluate_from_nautilus_cache` internals or the SCREENING/compat contract.
- Signal, indicator, or YAML strategy schema changes.

---

## Rationale for Scope Changes

### Auto Mode Deferred (HTTP 501)

The initial proposal included both Auto and Manual modes for Nautilus dispatch. Implementation
revealed that Auto mode (`/run` route) requires in-process asyncio coordination to dispatch
the worker subprocess, which exceeded the Phase 2 budget (PR2 line delta). The solution was:
- **Manual mode fully implemented**: single-strategy `/run-manual` with `use_nautilus=true` → Nautilus subprocess.
- **Auto mode deferred honestly**: `/run` with `use_nautilus=true` → HTTP 501 with clear message directing to Manual mode.
- **No silent fallback**: Auto with `use_nautilus=true` does NOT fall back to legacy generation; instead, the operator receives a transparent error prompting them to use Manual mode.

This preserves fidelity (SCREENING tag is honest; no silent downgrades) while deferring the asyncio integration work.

### LLM Mode Deferred

LLM mode (`/api/generator/llm/runs`) integration with Nautilus requires rearchitecting the
iterative prompt/iterate pattern to work within the subprocess boundary. This is a separate
scope item; LLM mode remains on the legacy path, unchanged.
