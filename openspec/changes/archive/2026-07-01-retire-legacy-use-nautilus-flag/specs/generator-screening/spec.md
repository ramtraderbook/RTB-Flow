# Delta for Generator Screening

## MODIFIED Requirements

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

## REMOVED Requirements

### Requirement: Pinned-False In-Process LLM Legacy Path

(Reason: dead code — the in-process LLM branch pinned to `use_nautilus=False` in `generator_routes.py` has no live caller; confirmed unused by its own code comment. Superseded by the unconditional Nautilus dispatch above.)
(Migration: None — no consumer relied on this branch. Callers of the LLM dispatch endpoint are unaffected since the branch was already unreachable in practice.)
