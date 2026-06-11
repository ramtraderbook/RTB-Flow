# Delta for nautilus-generator-screening

> Change: nautilus-generator-llm-dispatch
> Capability: nautilus-generator-screening (MODIFIED)
> Builds on: openspec/specs/nautilus-generator-screening/spec.md

---

## ADDED Requirements

### Requirement: LLM Iterator — Per-Iteration Nautilus Evaluation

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

### Requirement: Per-Iteration Feedback Loop Preserved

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

### Requirement: Micro-Run Row Lifecycle

Each ephemeral `generator_runs` row staged for a per-iteration micro-run MUST be deleted after
its `FitnessResult` is read. No orphan rows MAY persist after a completed or failed iteration.

#### Scenario: Micro-run row deleted after FitnessResult read

- GIVEN a micro-run row was created for iteration N's Nautilus evaluation
- WHEN the `FitnessResult` for that iteration has been read from the DB
- THEN the micro-run row is deleted from `generator_runs`
- AND no residual row remains after the iteration ends (success or failure)

---

### Requirement: Stop-Signal Honored During Subprocess Wait

When a stop is requested while awaiting a per-iteration subprocess, the loop MUST detect and
honor it within a bounded time (timeout + poll interval). The subprocess MUST be terminated if
still running when stop is detected.

#### Scenario: Stop during subprocess wait exits cleanly

- GIVEN an LLM run with `use_nautilus=true` and a subprocess pending for iteration N
- WHEN a stop is requested
- THEN the loop detects `stop_requested` within the configured poll interval
- AND the iteration exits without indefinite blocking

---

### Requirement: Adapter Robustness — Missing sortino_ratio

The `FitnessResult`→`IterationResult` adapter MUST default `sortino_ratio` to `0.0` when the
field is absent. `PromptBuilder` MUST read this field via `.get()` to prevent `KeyError`.

#### Scenario: sortino_ratio absent — defaults to 0.0

- GIVEN a `FitnessResult` that does not include `sortino_ratio`
- WHEN the adapter maps it to `IterationResult`
- THEN `sortino_ratio` is `0.0` in the result
- AND no exception is raised

---

## MODIFIED Requirements

### Requirement: Dispatch on Flag — Manual, Auto, and LLM Routes

`POST /api/generator/run-manual`, `POST /api/generator/run`, and `POST /api/generator/llm/runs`
MUST accept `use_nautilus: bool = False`. When `true`, each route MUST resolve the Nautilus venv
(raises HTTP 400 if absent). Manual and Auto routes dispatch strategies as a batch. LLM route
threads the flag through `config_json` to the `StrategyIterator`, which evaluates per-iteration
(batch-of-1 micro-run). When `false` (default) or absent, all routes MUST follow the legacy path
with zero changes.

(Previously: LLM mode was required to remain on the legacy path unconditionally.)

#### Scenario: use_nautilus=true routes to Nautilus worker (Manual)

- GIVEN `POST /api/generator/run-manual` with `use_nautilus: true`
- WHEN the route handler processes the request
- THEN execution is dispatched to the Nautilus subprocess worker
- AND the legacy `worker_manual.py` path is NOT invoked

#### Scenario: use_nautilus=true routes to Nautilus worker (Auto)

- GIVEN `POST /api/generator/run` with `use_nautilus: true`
- WHEN the route handler processes the request
- THEN strategies are generated via the combinator (default venv, in-process)
- AND execution is dispatched to the Nautilus subprocess worker
- AND the legacy in-process `_run_in_background` path is NOT invoked
- AND response is HTTP 200 with `mode: "nautilus_auto"`

#### Scenario: use_nautilus=true on LLM route threads flag to iterator

- GIVEN `POST /api/generator/llm/runs` with `use_nautilus: true`
- WHEN the route handler processes the request
- THEN `use_nautilus=true` is threaded through `config_json` to the `StrategyIterator`
- AND each iteration dispatches a batch-of-1 micro-run to the Nautilus subprocess worker

#### Scenario: use_nautilus absent or false — legacy path on all routes

- GIVEN `use_nautilus` absent or `false` on Manual, Auto, or LLM route
- WHEN the route handler processes the request
- THEN the legacy code path executes byte-for-byte unchanged
- AND no Nautilus subprocess is spawned

---

### Requirement: Legacy Mode Unchanged

`use_nautilus=false` (default) on Manual, Auto, and LLM routes MUST produce behavior identical
to the pre-change paths. No existing functionality is altered by this change.

(Previously: Also stated "The LLM mode MUST remain on the legacy path, unchanged" as an
unconditional constraint — this is now conditional on `use_nautilus=false`.)

#### Scenario: Legacy path byte-for-byte unchanged

- GIVEN `use_nautilus=false` (or absent) on any generator run
- WHEN the run completes
- THEN behavior is identical to a pre-change run with the same configuration

---

## Hard Constraints (Additive to Existing)

- **Import isolation**: the LLM worker process MUST NOT import `backend_nautilus`; the subprocess
  boundary is the only crossing point every iteration.
- **SCREENING inviolable**: all `FitnessResult` rows produced by LLM-mode Nautilus evaluation
  MUST carry `result_class="SCREENING"` (enforced by the unchanged `nautilus_batch_worker`).
- **No silent fallback**: missing venv → HTTP 400 pre-run; missing cache → hard error mid-iteration.
  Neither condition MAY route silently to the legacy engine.
