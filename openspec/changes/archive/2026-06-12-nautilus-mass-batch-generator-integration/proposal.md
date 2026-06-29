# Proposal: Nautilus Mass Batch / Generator Integration (B3)

## Intent

Close the operator-safety and documentation gaps exposed by the Nautilus mass-batch / Generator integration **without rebuilding what is already shipped**. The mass-batch dispatch path is DONE in all three Generator modes (Manual / Auto / LLM). Auto mode with `use_nautilus=true` already routes N strategies to `nautilus_batch_worker` in a single subprocess using the snapshot-outer amortization loop (ADR-1). The B3 slice tightens the operator contract: fail fast on missing cache coverage, make `SCREENING` semantics explicit at the dispatch boundary, and remove a stale statement in `NAUTILUS_COMPLETION_PLAN.md` that misreports "Mass batch PENDING".

## Quick path

1. Add a cache-coverage pre-flight check in `generator_routes.py` before spawning `nautilus_batch_worker`.
2. Reject the request with `HTTP 400` and an actionable payload (missing dates + build command) when coverage is incomplete.
3. Update `docs/NAUTILUS_COMPLETION_PLAN.md` to reflect that Auto-mode mass batch is DONE.
4. Defer UI cache build, fresh-replay promotion, and parallel batch eval to independent follow-up PRs.

## Scope

### In scope (B3 PR1)
- Pre-flight cache coverage check in `backend/api/generator_routes.py` for `use_nautilus=true` paths (Auto + Manual).
- Explicit `SCREENING` annotation surfaced to the operator in the pre-flight response and the dispatched run metadata.
- Documentation correction in `docs/NAUTILUS_COMPLETION_PLAN.md` (Mass batch status + cached result semantics).
- Tests covering: coverage gap, partial gap, all-covered, and stale COMPLETION_PLAN markers.

### Out of scope (deferred follow-ups)
- PR2: Nautilus cache build endpoint + Generator UI panel (~300 lines, medium risk).
- PR3: Fresh replay promotion workflow (SCREENING → VALIDATED) in the Generator UI (~150 lines).
- PR4: Parallel batch evaluation (Capa 3 for Nautilus cache) — defer until 100+ strategy sweeps are routine.
- LLM mode cannot be mass-batched (inherent to the feedback loop). Documented; not changed.

## Capabilities

### Modified Capabilities
- `nautilus-generator-screening`: pre-flight cache coverage check; explicit `SCREENING` contract at dispatch.
- `nautilus-cache-docs-playbook`: remove stale "Mass batch PENDING" line; reaffirm `SCREENING`-only semantics for cache-backed results.

### New Capabilities
- None (PR1 is operator-UX hardening of existing capabilities; no new spec files needed).

## Approach

- Pre-flight check: list `data/nautilus_indicator_cache/btcusdt_precise/YYYY-MM-DD__*.pkl.gz` for each day in `[date_from, date_to]`; compare against requested days. If any day is missing, return `400` with `{missing_dates, build_command}`. Check runs only when `use_nautilus=true` and `cache_mode` implies Nautilus-native cache — zero overhead for other paths.
- `SCREENING` semantics: assert that any Nautilus-cache-backed dispatch carries `result_class=SCREENING` in the spawned worker invocation metadata; reject if the contract regresses.
- Doc fix: replace "Mass batch PENDING" row in `NAUTILUS_COMPLETION_PLAN.md` with a "DONE (Auto mode mass batch via `nautilus_batch_worker`)" row. Cross-link to `NAUTILUS_BACKTESTER_USAGE.md` for the SCREENING contract.

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `backend/api/generator_routes.py` | Modified | Pre-flight coverage check + 400 response; ~30 lines. |
| `docs/NAUTILUS_COMPLETION_PLAN.md` | Modified | Replace stale "Mass batch PENDING" row. |
| `backend_nautilus/generator/nautilus_batch_worker.py` | Unchanged | Already mass-batch capable. |
| Frontend | Unchanged | UI receives HTTP 400 with actionable payload — no new component. |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| Pre-flight check on every dispatch adds latency | Low | Directory listing is O(days); only runs when `use_nautilus=true` and cache is requested. |
| Stale doc fix reintroduces confusion if future B-slice changes mass-batch topology | Low | Cross-link to `NAUTILUS_BACKTESTER_USAGE.md` + add ADR-1 reference in the row. |
| Cache key schema drift invalidates pre-flight signature | Low | Pre-flight uses the same key schema the worker validates; same `code_hash` + `actor_plan_hash` check. |
| Operator confusion if 400 message is uninformative | Medium | Payload must include the exact `build_cache_nautilus.py` command and the missing date list. |

## Rollback Plan

Revert the single PR. The pre-flight check is additive — without it, the system falls back to today's behavior (worker hard-fails mid-execution with `NAUTILUS_CACHE_MISSING`). The doc fix reverts a single line in `NAUTILUS_COMPLETION_PLAN.md`. No data migration, no breaking API change for successful requests.

## Success Criteria

- [ ] `POST /api/generator/auto` and `/api/generator/run-manual` with `use_nautilus=true` return `400` when Nautilus cache coverage is incomplete, with `missing_dates` and `build_command` in the response body.
- [ ] Same dispatch path with full coverage returns `200` and the worker runs to completion (`SCREENING` results).
- [ ] `NAUTILUS_COMPLETION_PLAN.md` no longer states "Mass batch PENDING"; Auto-mode mass batch is marked DONE.
- [ ] Pytest coverage: ≥4 tests (gap, partial gap, all-covered, stale-doc) all green.

## Future Slices (deferred — independent PRs)

- **PR2** (~300 lines, medium risk): `POST /api/cache/build-nautilus` + Generator UI cache build panel.
- **PR3** (~150 lines, medium risk): "Promote to VALIDATED" action in Generator results table.
- **PR4** (defer): Parallel batch eval (Capa 3 Nautilus) — high complexity, low near-term value.
