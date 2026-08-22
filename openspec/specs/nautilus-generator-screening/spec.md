# Nautilus Generator Screening Specification

> Capability: nautilus-generator-screening
> WU: 3.6 (nautilus-generator-integration) + WU 3.6 deferred half + nautilus-generator-llm-dispatch
> Delivery: Manual mode IMPLEMENTED; Auto mode IMPLEMENTED; LLM mode IMPLEMENTED

## Purpose

Generator Manual mode (`POST /api/generator/run-manual`), Auto mode (`POST /api/generator/run`),
and LLM mode (`POST /api/generator/llm/runs`) all evaluate strategies through the Nautilus engine
when `use_nautilus=true`, always tagged `result_class="SCREENING"`. The legacy engine is untouched
and remains the default (`use_nautilus=false`).

---

## Requirements

### Requirement: Engine Selection for Generator Runs

The Generator (AUTO, MANUAL, LLM dispatch) MUST use the Nautilus Cribado engine as the ONLY valid screening engine for every run. The legacy engine MUST NOT be reachable via any routing branch.

The `use_nautilus` field MUST remain accepted on the API request body for backward compatibility, but MUST NOT select between engines. `use_nautilus=true` or an absent `use_nautilus` field MUST dispatch to Nautilus Cribado unchanged. `use_nautilus=false` MUST be rejected as invalid input — it MUST NOT route to the legacy engine, and MUST NOT be silently coerced to `true`.

The same `use_nautilus=false` rejection rule MUST apply consistently whether the flag arrives in the live API request body OR is read from a previously persisted `generator_runs.config_json` record at run time.

(Previously: `use_nautilus=true` dispatched to Nautilus Cribado; `use_nautilus=false` dispatched to the legacy engine via `worker_manual.py`/subprocess for AUTO, MANUAL, and LLM flows, including a pinned-`False` in-process LLM branch.)

#### Scenario: Request body explicitly disables Nautilus

- GIVEN a Generator run request (AUTO, MANUAL, or LLM) with `use_nautilus: false` in the body
- WHEN the request is submitted
- THEN the API responds with HTTP 400
- AND the response message states the legacy path is retired and Nautilus is the only engine
- AND no run (backend job, subprocess, or DB row) is started

#### Scenario: Persisted config carries the legacy flag

- GIVEN a `generator_runs` row whose `config_json` contains `use_nautilus: false`, saved before this change
- WHEN that config is read back at run time (e.g. re-run, resume, or replay of a saved config)
- THEN the system responds with the same HTTP 400 retirement message as the live request-body case
- AND no legacy engine run is started

#### Scenario: Nautilus dispatch is unaffected

- GIVEN a Generator run request (AUTO, MANUAL, or LLM) with `use_nautilus: true` or the field omitted
- WHEN the request is submitted
- THEN the run dispatches to Nautilus Cribado exactly as before this change
- AND resulting signals, screening PnL/WR caveats, and promotion gates (SCREENING → VALIDATED) are unchanged
- AND existing parity/determinism tests for Nautilus dispatch remain green

#### Scenario: No frontend engine choice

- GIVEN a user opens the Generator UI (AUTO, MANUAL, or LLM panels)
- WHEN they configure and submit a run
- THEN no engine-selection toggle is present in the UI
- AND the submitted request always uses the Nautilus path (no `use_nautilus: false` can be produced by the UI)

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
- WHEN Manual or Auto dispatch with `use_nautilus=true` is attempted
- THEN HTTP 400 "Bad Request" is returned before any DB write or subprocess spawn
- WITH error message identifying the misconfiguration
- AND no Nautilus subprocess is launched

---

### Requirement: Batch Evaluation and Metric-Key Parity

The worker MUST write named YAMLs, call `batch_evaluate_from_nautilus_cache` once, adapt `avg_duration` to `avg_duration_seconds` and required keys, and persist one `SCREENING` result per strategy. Eligibility and priority MUST use only signal evidence, cleanliness, coverage, diversity, and stable identity. They MUST NOT use financial estimates; those MAY remain non-authoritative evidence.

(Previously: `FitnessEvaluator` financial metrics supplied the authoritative ranking.)

#### Scenario: N strategies produce N safely prioritized SCREENING results

- GIVEN N strategies and a valid cache for the requested range
- WHEN batch evaluation completes
- THEN N `SCREENING` results persist with metric-key parity
- AND eligibility and order exclude financial estimates

---

### Requirement: LLM Iterator — Per-Iteration Nautilus Evaluation (IMPLEMENTED)

When `use_nautilus=true`, the LLM iterator MUST evaluate each generated strategy as a batch-of-1
micro-run through the Nautilus subprocess worker. The legacy in-process evaluator MUST NOT be
invoked. Each iteration MUST: stage an ephemeral `generator_runs` row → spawn worker via
`NAUTILUS_VENV_PATH` → await completion (timeout-bounded) → read `FitnessResult` → delete row.

#### Scenario: LLM iteration dispatches to Nautilus worker

- GIVEN an LLM run with `use_nautilus=true`, valid venv, and valid cache for the requested range
- WHEN iteration N executes
- THEN the strategy is evaluated by the Nautilus worker subprocess (batch-of-1)
- AND no legacy in-process evaluator is invoked for that iteration

#### Scenario: venv missing — rejected before any DB write or iteration

- GIVEN `NAUTILUS_VENV_PATH` is absent or points to a non-existent executable
- WHEN `POST /api/generator/llm/runs` with `use_nautilus=true` is received
- THEN HTTP 400 is returned before any DB write or subprocess spawn

#### Scenario: cache missing — hard error, no legacy fallback

- GIVEN no Nautilus-native cache exists for the requested date range
- WHEN iteration N attempts evaluation
- THEN the iteration fails with a `NAUTILUS_CACHE_MISSING` error surfaced to the caller
- AND no legacy engine fallback occurs and no SCREENING result is silently replaced

---

### Requirement: Per-Iteration Feedback Loop Preserved (IMPLEMENTED)

After each Nautilus evaluation, `FitnessResult` MUST be adapted to `IterationResult` and fed to
iteration N+1's `PromptBuilder` — identical feedback semantics to the legacy path. The adapter
MUST map: `total_trades`, `total_pnl`, `profit_factor`, `win_rate`, `max_drawdown_pct`,
`avg_trade`, `sharpe_ratio`, `avg_duration_seconds`, `max_consecutive_losses`.

#### Scenario: Iteration N metrics appear in iteration N+1 prompt

- GIVEN iteration N completed Nautilus evaluation with valid metrics
- WHEN the iterator prepares iteration N+1
- THEN PromptBuilder receives the adapted IterationResult from iteration N
- AND all required feedback fields are present with the same structure as the legacy path

---

### Requirement: Micro-Run Row Lifecycle (IMPLEMENTED)

Each ephemeral `generator_runs` row staged for a per-iteration micro-run MUST be deleted after
its `FitnessResult` is read. No orphan rows MAY persist after a completed or failed iteration.

#### Scenario: Micro-run row deleted after FitnessResult read

- GIVEN a micro-run row was created for iteration N's Nautilus evaluation
- WHEN the `FitnessResult` for that iteration has been read from the DB
- THEN the micro-run row is deleted from `generator_runs`
- AND no residual row remains after the iteration ends (success or failure)

---

### Requirement: Stop-Signal Honored During Subprocess Wait (IMPLEMENTED)

When a stop is requested while awaiting a per-iteration subprocess, the loop MUST detect and
honor it within a bounded time (timeout + poll interval). The subprocess MUST be terminated if
still running when stop is detected.

#### Scenario: Stop during subprocess wait exits cleanly

- GIVEN an LLM run with `use_nautilus=true` and a subprocess pending for iteration N
- WHEN a stop is requested
- THEN the loop detects `stop_requested` within the configured poll interval
- AND the iteration exits without indefinite blocking

---

### Requirement: Adapter Robustness — Missing sortino_ratio (IMPLEMENTED)

The `FitnessResult`→`IterationResult` adapter MUST default `sortino_ratio` to `0.0` when the
field is absent. `PromptBuilder` MUST read this field via `.get()` to prevent `KeyError`.

#### Scenario: sortino_ratio absent — defaults to 0.0

- GIVEN a `FitnessResult` that does not include `sortino_ratio`
- WHEN the adapter maps it to `IterationResult`
- THEN `sortino_ratio` is `0.0` in the result
- AND no exception is raised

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

### Requirement: Legacy Mode Unchanged

`use_nautilus=false` (default) on Manual, Auto, and LLM routes MUST produce behavior identical
to the pre-change paths. No existing functionality is altered by this change.

#### Scenario: Legacy path byte-for-byte unchanged

- GIVEN `use_nautilus=false` (or absent) on any generator run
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
3. **Legacy default**: `use_nautilus=false` is the default; legacy paths are byte-for-byte unchanged.
4. **venv isolation**: `backend_nautilus` MUST NOT be imported in the main FastAPI process.
5. **Secrets/paths from config**: `NAUTILUS_VENV_PATH` from env/config only; never hardcoded or logged.
6. **No signal/indicator changes**: this change touches routing (Manual, Auto, and LLM modes), worker, DB, and UI only.
7. **Import isolation**: the LLM worker process MUST NOT import `backend_nautilus`; the subprocess boundary is the only crossing point every iteration.

---

## Non-Goals (out of WU 3.6 and nautilus-generator-llm-dispatch scope)

- Removing or replacing the legacy engine.
- Auto-building the Nautilus-native cache (operator prerequisite).
- Live/paper/testnet UI or execution changes.
- Changing `batch_evaluate_from_nautilus_cache` internals or the SCREENING/compat contract.
- Signal, indicator, or YAML strategy schema changes.

---

## Rationale for Scope Decisions

### Auto Mode Implementation

Auto mode (`/run`) dispatches to the Nautilus subprocess worker when `use_nautilus=true`,
mirroring the Manual mode pattern. Strategy generation via the combinator remains in-process
(default venv), and strategies are staged as `generated_strategies:[{name,yaml}]` in `config_json`
for the worker. The watcher task pattern from Manual mode is reused. Legacy path is byte-for-byte
unchanged when `use_nautilus=false`.

### LLM Mode Implementation

LLM mode (`/api/generator/llm/runs`) integration with Nautilus preserves the iterative feedback loop
by evaluating each generated strategy as an ephemeral batch-of-1 micro-run via the Nautilus subprocess
worker. The `use_nautilus` flag is threaded from the route through `config_json` to `StrategyIterator`,
which dispatches per-iteration micro-runs. Each iteration: stage micro-run → spawn worker → await result
→ adapt `FitnessResult` to `IterationResult` for the next prompt → delete micro-run row. This approach
reuses the unchanged worker and maintains per-iteration feedback semantics while gaining SCREENING
validation and full Nautilus fidelity.
