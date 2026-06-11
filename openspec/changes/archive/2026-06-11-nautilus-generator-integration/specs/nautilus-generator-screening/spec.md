# Nautilus Generator Screening Specification

> Change: nautilus-generator-integration · WU 3.6
> Capability: nautilus-generator-screening (NEW — no prior spec)

## Purpose

Auto and Manual generator modes MUST evaluate strategies through the Nautilus engine
(batch, cache-backed) behind a `use_nautilus` flag, always tagged `result_class="SCREENING"`.
The legacy engine is untouched and remains the default. LLM mode stays on the legacy path.

---

## Requirements

### Requirement: Dispatch on Flag — Auto and Manual Routes

`POST /api/generator/run` and `POST /api/generator/run-manual` MUST accept
`use_nautilus: bool = False`. When `true`, the route MUST dispatch to the Nautilus
subprocess worker. When `false` (default) or absent, the route MUST follow the legacy
path with zero changes. LLM mode (`/api/generator/llm/runs`) MUST remain on the legacy
path unchanged.

#### Scenario: use_nautilus=true routes to Nautilus worker

- GIVEN POST `/api/generator/run` with `use_nautilus: true`
- WHEN the route handler processes the request
- THEN execution is dispatched to the Nautilus subprocess worker
- AND the legacy `_backtest_single` / `worker_manual.py` path is NOT invoked

#### Scenario: use_nautilus absent or false routes to legacy

- GIVEN POST `/api/generator/run` with `use_nautilus` absent or `false`
- WHEN the route handler processes the request
- THEN the legacy code path executes byte-for-byte unchanged
- AND no Nautilus subprocess is spawned

---

### Requirement: venv Isolation — Worker Runs Under .venv-nautilus

The Nautilus subprocess worker MUST be invoked via the Python interpreter resolved from
`NAUTILUS_VENV_PATH` (env variable or config). This path MUST NEVER be hardcoded.
The main FastAPI process MUST NOT import any symbol from `backend_nautilus`. If
`NAUTILUS_VENV_PATH` is absent or points to a non-existent path, dispatch MUST fail with
a clear error surfaced to the UI.

#### Scenario: venv path from config; main process stays clean

- GIVEN `NAUTILUS_VENV_PATH` resolves to a valid `.venv-nautilus` interpreter
- WHEN the route handler dispatches to the Nautilus worker
- THEN the subprocess uses that interpreter
- AND no `backend_nautilus` import occurs in the main FastAPI process

#### Scenario: venv path missing or invalid — clear error

- GIVEN `NAUTILUS_VENV_PATH` is absent or points to a non-existent executable
- WHEN dispatch is attempted
- THEN an error identifying the misconfiguration is surfaced to the UI
- AND no Nautilus subprocess is launched

---

### Requirement: Batch Evaluation and Metric-Key Parity

The worker MUST write all generated strategy dicts as named YAML files to a shared tmpdir,
call `batch_evaluate_from_nautilus_cache` once (single amortized load), adapt
`avg_duration` → `avg_duration_seconds` (and any other missing metric keys required by
`FitnessEvaluator`), run `FitnessEvaluator.evaluate()` per result, and write `FitnessResult`
rows to the DB.

#### Scenario: N strategies → N FitnessResults, correctly ranked

- GIVEN N generated strategy dicts and a pre-built Nautilus cache for the requested range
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

- GIVEN a completed Nautilus generator run
- WHEN `FitnessResult` rows for this run are read from the DB
- THEN every row produced by this flow has `result_class="SCREENING"`

#### Scenario: UI shows SCREENING indicator and promotion note

- GIVEN results from a `use_nautilus=true` run are displayed in the Generator UI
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
- WHEN the worker attempts evaluation
- THEN the run fails and a descriptive error is visible in the Generator UI
- AND no `FitnessResult` rows produced by the legacy engine are written for this run

---

### Requirement: Legacy and LLM Modes Untouched

`use_nautilus=false` (default) MUST produce byte-for-byte identical results to the
pre-change Auto and Manual paths. The LLM mode MUST remain on the legacy path, unchanged.

#### Scenario: Legacy path byte-for-byte unchanged

- GIVEN `use_nautilus=false` (or absent) on any Auto or Manual generator run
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

1. **SCREENING inviolable**: no result from this flow may carry a class other than `SCREENING`.
2. **No silent fallback**: missing cache → hard error surfaced to UI. Never route to legacy engine.
3. **Legacy/LLM default**: `use_nautilus=false` is the default; legacy and LLM paths are byte-for-byte unchanged.
4. **venv isolation**: `backend_nautilus` MUST NOT be imported in the main FastAPI process.
5. **Secrets/paths from config**: `NAUTILUS_VENV_PATH` from env/config only; never hardcoded or logged.
6. **No signal/indicator changes**: this change touches routing, worker, DB, and UI only.

---

## Non-Goals (out of WU 3.6 scope)

- LLM mode Nautilus evaluation (deferred to a future slice).
- Removing or replacing the legacy engine.
- Auto-building the Nautilus-native cache (operator prerequisite).
- Live/paper/testnet UI or execution changes.
- Changing `batch_evaluate_from_nautilus_cache` internals or the SCREENING/compat contract.
- Signal, indicator, or YAML strategy schema changes.
