# Tasks: nautilus-cache-hash-and-copy-hardening

Change #2 of 2. Closes two latent traps in the Nautilus indicator cache:
Finding A (A2-ONLY) — builders lack a full-plan guard; the `actor_planner.py`-into-`code_hash` gap is
LATENT and DEFERRED (folded into the operator's next deliberate rebuild, not this change);
Finding B — `snapshot_copy` and `_feed_snapshot` one-level copy allows nested-mutation bleed-through.

Strict TDD is ENABLED. Every behavioral change follows: (1) write failing test, (2) implement,
(3) green, (4) existing tests still pass.

Test command:
```
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/
```

**No `code_hash` bump in this change. No rebuild triggered.** The 26h+ full rebuild is run by the
operator (Ramiro) himself, once, only after all bugs are fixed and he decides to backtest — and the
deferred A1 hash addition rides along with THAT rebuild (the bump is free then). See design ADR-1.

---

## Work Units

Two independent work units. Each maps to a single conventional commit (tests travel with the code).
Commit WU-A first; WU-B can start after T-B1-RED is written (no production dependency on WU-A).

```
WU-A: full-plan builder guard      (Finding A — A2 only)
WU-B: container-recursive isolation (Finding B)
```

---

## WU-A — Cache Builder Full-Plan Guard

Satisfies spec: `specs/cache-key-integrity/spec.md`
Design refs: §2 (Finding A, A2), ADR-1, ADR-3, ADR-4

> **DEFERRED (not in this change):** adding `actor_planner.py` to `_compute_hash_for_backend_nautilus`
> (A1) and its membership/exclusion tests, and the optional `_code_hash_specific_files()` extraction.
> These land at the operator's next rebuild. WU-A here is the GUARD only — it does NOT touch
> `cache.py`'s hash function and does NOT bump `code_hash`. `_engine_order_hash` stays UNTOUCHED.

### [x] T-A1 — RED: Write test_cache_builder_full_plan_guard.py

**Parallelism:** can be written in parallel with T-B1.
**Files touched:** `backend_nautilus/tests/test_cache_builder_full_plan_guard.py` (NEW)

Write a failing test file. Do NOT run green yet.

Cases:

**A2a — guard rejects a pruned plan:**
- Call `assert_full_canonical_plan(plan_for_strategies(["<any_single_strategy>"]))` where
  `plan_for_strategies` returns a plan with fewer than 19 actors.
- Expect `CacheBuildPlanError` to be raised.
- Currently no guard exists → FAIL (ImportError / no raise).

**A2b — guard accepts the full canonical plan:**
- Call `assert_full_canonical_plan(full_actor_plan())`.
- Assert no exception is raised.
- Currently no guard → FAIL (ImportError / AttributeError).

**A2-reorder — reordered full plan RAISES (belt-and-suspenders):**
- Build a stub plan whose `actors` contain the SAME 19 actors as `FULL_ACTOR_ORDER` but REORDERED
  (e.g. swap two entries).
- Call `assert_full_canonical_plan(stub)`; expect `CacheBuildPlanError`.
- This locks the guard as an ORDER-SENSITIVE LIST comparison (never `set()`), intentional overlap with
  `_engine_order_hash`. Currently no guard → FAIL.

**A2c — both builder call sites invoke the guard (IN-PROCESS):**
- The CLI worker `_build_chunk` runs inside a `multiprocessing.Pool`, so monkeypatching
  `assert_full_canonical_plan` in the test process does NOT reach the worker. Do NOT attempt
  cross-process monkeypatching.
- CLI path test: exercise the GUARD CALL SITE DIRECTLY IN-PROCESS. Construct a pruned/stub plan and
  call the same `assert_full_canonical_plan(plan)` the worker calls, asserting it raises
  `CacheBuildPlanError`. (Optionally call the extracted call-site helper if one is introduced, but the
  minimal form is asserting the guard itself raises on the pruned plan in-process.)
- Facade path test (`nautilus_cache.py::build_nautilus_cache`, runs in-process): monkeypatch
  `assert_full_canonical_plan` to a spy; trigger a short/mocked build; assert the spy was called at
  least once BEFORE `build_raw_actors_and_strategy` is reached.
- Currently guard does not exist → FAIL.

Confirm test file runs and FAILS before moving on.

---

### [x] T-A2 — GREEN: Add CacheBuildPlanError + assert_full_canonical_plan + wire both builders

**Sequential after:** T-A1 is written and red.
**Files touched:**
- `backend_nautilus/backtest/cache_build_core.py`
- `backend_nautilus/nautilus_cache.py`
- `scripts/build_cache_nautilus.py`

Steps:

**cache_build_core.py:**

1. Verify import graph: `actor_planner` imports only `signals.models` (no cycle). Confirm before
   adding the deferred import inside the guard.

2. Add error class as a LOCAL `RuntimeError` subclass at the TOP of `cache_build_core.py` (NOT a
   `cache.py::CacheContractError` subclass — keeps `cache_build_core.py` stdlib-only / D1-compliant,
   no import edge back into `cache.py`):
   ```python
   class CacheBuildPlanError(RuntimeError):
       """Raised when a cache builder passes a non-full actor plan to the cache.

       The Nautilus indicator cache is FULL-CANONICAL only (all 19 actors in FULL_ACTOR_ORDER).
       Wiring a dependency-pruned plan requires a deliberate code_hash bump + full rebuild.
       This error surfaces that wiring before any stale cache can be written or served.
       """
   ```

3. Add guard function (module-level, picklable by reference — same constraint as `replay_one_day`).
   Keep it an ORDER-SENSITIVE LIST comparison (never `set()`):
   ```python
   def assert_full_canonical_plan(plan: Any) -> None:
       """Guard: cache builders MUST drive the full canonical actor plan (all 19 actors).

       Called by both the facade (nautilus_cache.py) and the CLI (_build_chunk) immediately
       after plan = full_actor_plan(), before build_raw_actors_and_strategy(...).
       The import is deferred to avoid heavy module-scope deps at worker-spawn time.
       A reordered full plan correctly RAISES (list comparison is order-sensitive) —
       intentional belt-and-suspenders with _engine_order_hash.
       """
       from backend_nautilus.backtest.actor_planner import FULL_ACTOR_ORDER

       actors = list(getattr(plan, "actors", []))
       if actors != list(FULL_ACTOR_ORDER):
           raise CacheBuildPlanError(
               "Cache builder received a non-canonical actor plan. The Nautilus cache "
               "is FULL-CANONICAL only. Wiring a dependency-pruned plan requires adding "
               "actor_planner.py's selection to code_hash AND a full rebuild.\n"
               f"  expected actors = {list(FULL_ACTOR_ORDER)}\n"
               f"  received actors = {actors}"
           )
   ```

**nautilus_cache.py (facade):**

4. Locate the line `plan = full_actor_plan()` (~line 324).
5. Insert immediately after (before `build_raw_actors_and_strategy` call):
   ```python
   assert_full_canonical_plan(plan)
   ```
6. Add import of `assert_full_canonical_plan` from `cache_build_core`.

**scripts/build_cache_nautilus.py (CLI worker `_build_chunk`):**

7. Locate the line `plan = full_actor_plan()` (~line 211).
8. Insert immediately after (before `build_raw_actors_and_strategy` call):
   ```python
   assert_full_canonical_plan(plan)
   ```
9. Add import of `assert_full_canonical_plan` from `cache_build_core`.

10. Do NOT add a guard call in `cache_verify.py` — it also calls `full_actor_plan()` but is a READ-ONLY
    spot-check that writes no cache; the guard is deliberately omitted there (design §4).

11. Run `pytest backend_nautilus/tests/test_cache_builder_full_plan_guard.py` — all A2a/A2b/A2-reorder/
    A2c cases must be GREEN.

---

### [x] T-A3 — PARITY: Existing suite still green after WU-A

**Sequential after:** T-A2 is green.
**Files touched:** none (read-only verification step).

Run full test suite:
```
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/
```

Gate: ALL previously passing tests must remain green.
Key suites to verify:
- `test_cache_contract.py` — cache key contract (UNCHANGED: no `code_hash` bump in this change)
- `test_cache_parallel_fidelity.py` — chunk/warmup fidelity
- `test_backtest_determinism.py` — bit-exact determinism
- `test_actor_plan_guard.py` (if pre-existing) — actor plan invariants
- `test_actor_planner_parity.py` — planner output parity
- `test_incremental_build.py` — incremental cache build

The guard is build-time only and does not change indicator math or any cache key, so the existing 26h
cache stays valid. No rebuild is triggered by WU-A.

---

**WU-A commit:**
```
feat(cache): add full-plan builder guard (assert_full_canonical_plan)

- Add CacheBuildPlanError (local RuntimeError subclass) + assert_full_canonical_plan
  to cache_build_core.py; order-sensitive list comparison against FULL_ACTOR_ORDER
- Wire guard in nautilus_cache.py and scripts/build_cache_nautilus.py after
  full_actor_plan(), before build_raw_actors_and_strategy()
- Guard makes the FULL-CANONICAL cache invariant enforced, neutralizing the latent
  actor_planner.py code_hash gap WITHOUT bumping code_hash or invalidating the cache
- No code_hash bump; existing cache stays valid (A1 hash addition deferred to the
  operator's next deliberate rebuild — see design ADR-1)
- Tests: test_cache_builder_full_plan_guard.py (A2a/A2b/A2-reorder/A2c in-process)
```

---

## WU-B — Snapshot Isolation

Satisfies spec: `specs/snapshot-isolation/spec.md`
Design refs: §3 (Finding B), ADR-5, ADR-6

### [x] T-B1 — RED: Write test_snapshot_copy_nested_isolation.py (partial — failing cases only)

**Parallelism:** can be written alongside T-A1 (independent test file).
**Sequential constraint:** must be written and confirmed RED before T-B2.
**Files touched:** `backend_nautilus/tests/test_snapshot_copy_nested_isolation.py` (NEW)

Write the FAILING cases first. Do NOT add T-B3 bitexact cases yet (those land in T-B3).

**B-write — earlier snapshot corrupted by later in-place nested mutation:**
- Construct a realistic `values` store with `bar_stats_4h_history = [{"close": 100.0, "open": 99.5}]`
  (this is the real shape: `list[dict]`; confirm key name against the actual registry or use a
  fixture that mirrors the real shape).
- Call `snapshot_copy(values)` → snapshot_A.
- Simulate actor updating: append a new entry to the history list in `values`, then take
  `snapshot_copy(values)` → snapshot_B.
- Mutate a key in `snapshot_B["bar_stats_4h_history"][0]` IN PLACE (e.g. `["close"] = 999.0`).
- Assert `snapshot_A["bar_stats_4h_history"][0]["close"] == 100.0` (must not be corrupted).
- On current one-level copy the inner dicts are shared → `snapshot_A` is corrupted → FAIL.

**B-read — batch sibling context bleed-through:**
- Construct a `values` dict with a nested `bar_stats_4h_history = [{"high": 50000.0}]`.
- Simulate `_feed_snapshot` by calling `isolate_containers` (or today's `{k: copy(v) ...}` pattern)
  for two simulated strategy contexts: `registry_A = {k: copy(v) for k, v in values.items()}`,
  `registry_B = {k: copy(v) for k, v in values.items()}`.
- Mutate `registry_A["bar_stats_4h_history"][0]["high"] = 99999.0` IN PLACE.
- Assert `registry_B["bar_stats_4h_history"][0]["high"] == 50000.0`.
- On current one-level copy the inner dicts are shared → bleed → FAIL.

**B-tuple — tuple-wrapping-a-dict bleed-through (forces tuple recursion):**
- Construct a `values` dict with a tuple that WRAPS a mutable: `{"wrapped": ({"k": 1},)}`.
- Produce two contexts the same way as B-read (one-level copy / `isolate_containers`).
- Mutate context A: `registry_A["wrapped"][0]["k"] = 999` IN PLACE.
- Assert `registry_B["wrapped"][0]["k"] == 1`.
- On a helper that passes tuples through by reference, the inner dict is shared → FAIL. This proves the
  tuple-recursion requirement (design §3 edge cases).

Confirm test file runs and all three cases FAIL before moving on.

---

### [x] T-B2 — GREEN: Add isolate_containers (recurse dict/list/set/tuple) + apply at both copy sites

**Sequential after:** T-B1 is written and the three cases are red.
**Files touched:**
- `backend_nautilus/backtest/cache.py`
- `backend_nautilus/backtest/nautilus_cache_evaluator.py`

Steps:

**cache.py — add isolate_containers helper:**

1. Add the following module-level function (place near or above `snapshot_copy`). It MUST recurse into
   `tuple` too (a tuple can wrap a mutable):
   ```python
   def isolate_containers(value: Any) -> Any:
       """Container-recursive isolation copy.

       Recursively rebuilds dict/list/set/tuple containers so that no mutable container
       (or mutable wrapped inside a tuple) is shared between snapshots or between
       batch-strategy contexts. Immutable scalar leaves (int, float, str, bool, None)
       are returned as-is (they cannot be mutated in place; sharing them is safe and
       avoids scalar copying).

       PRECONDITION: registry snapshot values are acyclic (JSON-shaped data).
       Plain recursion is intentional; do NOT add memo/cycle handling here.
       """
       if isinstance(value, dict):
           return {k: isolate_containers(v) for k, v in value.items()}
       if isinstance(value, list):
           return [isolate_containers(v) for v in value]
       if isinstance(value, set):
           return {isolate_containers(v) for v in value}
       if isinstance(value, tuple):
           return tuple(isolate_containers(v) for v in value)
       # Immutable scalar leaf (int, float, str, bool, None) — safe to share.
       return value
   ```

2. In `snapshot_copy()` (write path, ~lines 289-315): replace the top-level-copy logic for
   `list`/`dict` values with `isolate_containers(v)`. The outer dict rebuild stays the same;
   only the per-value copy changes.
   Before: `{k: list(v) if isinstance(v, list) else dict(v) if isinstance(v, dict) else v ...}`
   After: `{k: isolate_containers(v) for k, v in store.items()}`
   (or equivalent; match the actual code structure exactly).

**nautilus_cache_evaluator.py — apply at _feed_snapshot (read/batch path):**

3. Locate `_feed_snapshot` (read path, ~line 268-276). Replace the one-level per-value copy
   with `isolate_containers(v)`:
   Before (approximate): `registry[k] = list(v) if isinstance(v, list) else dict(v) if ... else v`
   After: `registry[k] = isolate_containers(v)`
   Import `isolate_containers` from `cache` (`cache.py` is the natural home since it already owns
   `snapshot_copy`; verify no circular import).

4. Also confirm the batch hot path in `_batch_evaluate` (~lines 530-557): if `_snapshot_values`
   returns `snap.values` directly (shared dict fanned to N contexts), the isolation is enforced
   by `_feed_snapshot` being called per context. Verify this is the actual call path; if the
   fan-out bypasses `_feed_snapshot`, apply `isolate_containers` at the fan-out point instead.

5. Run `pytest backend_nautilus/tests/test_snapshot_copy_nested_isolation.py` — B-write, B-read and
   B-tuple cases must turn GREEN.

---

### [x] T-B3 — GREEN + BITEXACT: Add bitexact and structural-equality cases

**Sequential after:** T-B2 is green (B-write, B-read, B-tuple pass).
**Files touched:** `backend_nautilus/tests/test_snapshot_copy_nested_isolation.py` (extend)

Add the following cases to the test file:

**B-bitexact-structural:**
- Call `isolate_containers(store)` where `store` is a realistic snapshot-shaped dict
  (scalars, nested lists, nested dicts, including a `bar_stats_4h_history = [{"close": 100.0}]`).
- Assert `result == store` (structural equality holds; no value is dropped or mutated).

**B-bitexact-immutable-shared (perf intent):**
- Build a `store` with immutable leaves: `{"price": 50000.0, "label": "open", "count": 42}`.
- `result = isolate_containers(store)`.
- Assert `result["price"] is store["price"]` — immutable float shared by reference (no copy).
- Assert `result["label"] is store["label"]` — immutable str shared.
- Assert `result["count"] is store["count"]` — immutable int shared.
  (This encodes the performance intent: scalar leaves are never copied.)

**B-bitexact-happy-path (published values unchanged):**
- Import a fixture snapshot or use a minimal synthetic day (no actual replay needed).
  Alternatively: assert that `isolate_containers(values) == values` for a representative
  snapshot dict pulled from a real or synthetic cache file.
- This is the no-regression smoke: the helper produces structurally-equal data, so
  published indicator values are unchanged by the isolation (ADR-6).

Run full test file: all cases (B-write, B-read, B-tuple, B-bitexact-*) must be GREEN.

---

### [x] T-B4 — BENCHMARK (MANDATORY pre-merge gate): read-path cost of isolate_containers — DONE: gate caught 17x/~20h regression; read path reverted to one-level (zero regression), isolate_containers kept write-path-only (~1.3min/build). Design ADR-5 revised.

**Sequential after:** T-B3 is green.
**Files touched:** none required to ship (ad-hoc/throwaway bench script or a `pytest` bench marked
`@pytest.mark.benchmark`/skipped-by-default is acceptable; the deliverable is the measured number).

`isolate_containers` runs on the SCREENING hot path (`_feed_snapshot`: ~1000 strategies × ~288
snapshots/day × ~180 days). Before merge, measure the read-path cost:

1. Build a realistic batch: ~100 strategies × ~10 days of snapshots including the real nested shapes
   (`bar_stats_*_history` `list[dict]`, plus any tuple-wrapped values if present).
2. Time `_feed_snapshot` (or the per-value copy in isolation) with `isolate_containers` vs the current
   one-level copy over that batch.
3. Record the result (absolute time + % delta) in the PR description.
4. GATE: confirm NO unacceptable regression. If the container-recursive copy regresses the hot path
   unacceptably, gate/optimize the read-path copy before merge (the write-path copy is build-only and
   not on the hot path). Do NOT label the cost "acceptable" without this number.

---

### [x] T-B5 — PARITY: Existing suite still green after WU-B

**Sequential after:** T-B3 is green (benchmark T-B4 can run in parallel with this).
**Files touched:** none (read-only verification step).

Run full test suite:
```
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/
```

Gate: ALL previously passing tests must remain green.
Key suites to verify:
- `test_backtest_determinism.py` — bit-exact determinism (isolate_containers must not break it)
- `test_cache_snapshot_isolation.py` (pre-existing) — cache snapshot isolation contract
- `test_batch_evaluator.py` — batch evaluator behavior
- `test_cache_parallel_fidelity.py` — chunk/warmup fidelity (values unchanged)
- `test_native_parity.py`, `test_native_parity_multiday.py` — end-to-end fidelity

If any test breaks: fix before committing WU-B. `isolate_containers` must produce `== store`
(structurally equal) to preserve bit-exact values.

Note: code_hash is NOT bumped by WU-B (ADR-6). Existing on-disk cache stays valid under WU-B.

---

**WU-B commit:**
```
feat(cache): container-recursive snapshot isolation at write and read paths

- Add isolate_containers() helper to cache.py: recurses dict/list/set/tuple,
  passes immutable scalar leaves through by reference (no scalar copying)
- Apply at snapshot_copy() write path (cache.py) and _feed_snapshot()
  read/batch path (nautilus_cache_evaluator.py)
- Fixes latent nested-mutation bleed-through in batch evaluation where
  N strategy contexts shared inner-dict references (bar_stats_*_history),
  including the tuple-wrapping-a-dict shape
- No code_hash bump (ADR-6): published values unchanged, existing cache valid
- Read-path cost benchmark-gated before merge (see PR description)
- Tests: test_snapshot_copy_nested_isolation.py (B-write, B-read, B-tuple, B-bitexact-*)
```

---

## T-DOC — Deferred-A1 note for the operator's next rebuild

**Parallelism:** independent; can ship with WU-A commit or as a separate docs commit.
**Files touched:** `docs/NAUTILUS_BACKTESTER_USAGE.md`

This change does NOT trigger a rebuild. Document the DEFERRED follow-up so the operator folds it into
his next deliberate 26h+ rebuild (not a post-merge action):

```markdown
### Deferred follow-up — actor_planner.py into code_hash (next deliberate rebuild)

nautilus-cache-hash-and-copy-hardening (Change #2 of 2) added a build-time full-plan GUARD
(assert_full_canonical_plan) that neutralizes the latent actor_planner.py code_hash gap WITHOUT
bumping code_hash — so the existing cache stays valid and no rebuild is forced by that change.

When you next run a deliberate full rebuild (after all bugs are fixed, ~26h+), ALSO append
actor_planner.py to _compute_hash_for_backend_nautilus's specific-files list in the same pass.
The bump is free during a rebuild you are running anyway, and it closes the latent gap permanently.
Values remain bit-exact (the bump invalidates files, not indicator math).
```

This is informational; it adds NO automated task to this change.

---

## Execution Order

```
T-A1 (RED) ── T-A2 (GREEN) ── T-A3 (PARITY) ── [WU-A commit]  (+ T-DOC folds in)

T-B1 (RED) ── T-B2 (GREEN) ── T-B3 (BITEXACT GREEN) ──┬── T-B4 (BENCHMARK gate) ──┐
                                                       └── T-B5 (PARITY) ──────────┴── [WU-B commit]
```

T-A1 and T-B1 (the RED steps) can be written in parallel.
WU-B does NOT depend on WU-A completing; it can start once T-B1 is confirmed red.
T-B4 (benchmark) is a MANDATORY pre-merge gate for WU-B; T-B5 (parity) can run alongside it.
T-DOC folds into the WU-A commit (or a follow-up docs commit).

---

## Review Workload Forecast

Scope SHRANK vs the prior A3 plan: A1 (the `cache.py` hash edit + its membership/exclusion test file +
`_code_hash_specific_files()` extraction) is DEFERRED, so `cache.py`'s hash function is untouched and
one full test file is dropped. The benchmark task adds no shippable production lines.

| Metric | Estimate |
|--------|----------|
| New test lines | ~150 (2 files: guard ~70, isolation ~80) |
| Production code changes | ~75 (cache.py ~50 isolate_containers, cache_build_core.py ~35 guard+error, nautilus_cache.py ~4, build_cache_nautilus.py ~4, nautilus_cache_evaluator.py ~8, docs ~12) |
| **Total estimated changed lines** | **~225** |
| 400-line budget risk | **Low** (well within budget; A1 removal cut ~120 lines) |
| Chained PRs recommended | **No** — single PR at ~225 lines; both work units in the same change |
| Decision needed before apply | **No** — proceed with two commits in one PR |
| Suggested PR shape | One PR, two work-unit commits (WU-A guard + WU-B isolation); each commit self-contained and independently rollback-safe |

The benchmark (T-B4) is a gating MEASUREMENT, not a line-count contributor. If the implementation
surprises and exceeds 400 lines, split into PR-A (WU-A) and PR-B (WU-B) in stacked-to-main order;
neither depends on the other.

---

## Spec Coverage Map

| Task | Requirement satisfied |
|------|-----------------------|
| T-A1 | cache-key-integrity: cache builder must use full actor plan (A2a/A2b/A2-reorder/A2c, RED proof) |
| T-A2 | cache-key-integrity: `assert_full_canonical_plan` guard in both builders; non-full/reordered plan raises `CacheBuildPlanError` |
| T-A3 | All specs: regression gate (existing parity/determinism/cache-contract suites pass; no `code_hash` bump) |
| T-B1 | snapshot-isolation: B-write / B-read / B-tuple scenarios FAIL on current code (red proof) |
| T-B2 | snapshot-isolation: nested-mutation isolation holds for `bar_stats_*_history` and tuple-wrapped mutables (write + read paths) |
| T-B3 | snapshot-isolation: copy hardening does not change published values (bitexact, structural equality, immutable-shared) |
| T-B4 | snapshot-isolation: read-path cost benchmark-gated before merge (no unacceptable regression) |
| T-B5 | snapshot-isolation: determinism preserved end-to-end |
| T-DOC | Operational: deferred A1 (actor_planner.py → code_hash) recorded for the operator's next rebuild |

> DEFERRED (not satisfied in this change, folded into the operator's rebuild): cache-key-integrity
> requirement "actor_planner.py included in code_hash". The ACTIVE cache-key-integrity requirement here
> is the full-plan builder guard. See `specs/cache-key-integrity/spec.md`.
