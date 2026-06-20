# Delta for Cache Key Integrity

This change is TIER-2B-ONLY for this capability: it extends the existing full-canonical-plan guard
(`assert_full_canonical_plan()` / `CacheBuildPlanError`, established by the in-tree change
`nautilus-cache-hash-and-copy-hardening`) to the shared builder seam
`build_raw_actors_and_strategy()` (`backend_nautilus/backtest/engine_runner.py:793`), which today
is the one path that constructs actor plans without the guard.

## ADDED Requirements

### Requirement: Shared Builder Seam Enforces the Full-Canonical-Plan Guard

`build_raw_actors_and_strategy()` (`backend_nautilus/backtest/engine_runner.py`) MUST call
`assert_full_canonical_plan(plan)` on the actor plan it receives, before that plan is used to
construct actors or produce any cache artifact. This closes the one seam not already covered by
the two cache builders (`nautilus_cache.py`, `scripts/build_cache_nautilus.py`), so that no code
path — shared or builder-specific — can drive a non-canonical (reordered or pruned) actor plan
through to a written or served cache artifact under a colliding `code_hash` / `actor_plan_hash`.

(Previously: `assert_full_canonical_plan()` was wired into both cache builders but not into the
shared builder they both call through. A caller reaching `build_raw_actors_and_strategy()` with a
reduced or reordered plan — for example via a future caller that does not route through either
existing cache builder's own guard call — could produce a poisoned cache artifact undetected.)

#### Scenario: Canonical full plan passes the shared-seam guard

- GIVEN a caller of `build_raw_actors_and_strategy()` constructing the full canonical plan via
  `full_actor_plan()` (all 19 actors, `FULL_ACTOR_ORDER`, no pruning)
- WHEN `build_raw_actors_and_strategy()` runs
- THEN `assert_full_canonical_plan(plan)` does not raise and actor/strategy construction proceeds

#### Scenario: Reduced plan raises before any cache artifact is produced

- GIVEN a caller of `build_raw_actors_and_strategy()` supplying a dependency-pruned actor plan
  (fewer than 19 actors)
- WHEN `build_raw_actors_and_strategy()` runs
- THEN it raises `CacheBuildPlanError` before constructing any actor, strategy, or cache artifact
- AND no partial or poisoned cache artifact is written or served as a result of that call

#### Scenario: Reordered plan raises before any cache artifact is produced

- GIVEN a caller of `build_raw_actors_and_strategy()` supplying a plan whose `actors` contain the
  same 19 actors as `FULL_ACTOR_ORDER` but in a different order
- WHEN `build_raw_actors_and_strategy()` runs
- THEN it raises `CacheBuildPlanError` (order-sensitive list comparison, consistent with the
  existing guard's behavior at the two cache-builder call sites)
- AND no cache artifact is produced from that call

#### Scenario: Existing cache-builder call sites remain unaffected (no double-guard regression)

- GIVEN the two existing cache builders (`nautilus_cache.py`, `scripts/build_cache_nautilus.py`)
  that already call `assert_full_canonical_plan(plan)` before calling
  `build_raw_actors_and_strategy()`
- WHEN they run with a canonical full plan after this change lands
- THEN the build proceeds exactly as before (calling the guard twice on an already-canonical plan
  is a no-op; no new failure is introduced for already-compliant callers)

#### Scenario: Non-cache-build callers of the shared seam are also protected

- GIVEN any other caller of `build_raw_actors_and_strategy()` that does not go through either
  existing cache builder's own guard call (e.g. a live/paper path or a future caller)
- WHEN it supplies a non-canonical plan
- THEN the shared-seam guard still raises `CacheBuildPlanError`, regardless of which caller invoked
  it
