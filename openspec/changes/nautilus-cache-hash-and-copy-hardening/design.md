# Design: nautilus-cache-hash-and-copy-hardening

Architecture-level HOW for the cache-key-integrity + defensive-copy hardening change (Change #2 of 2,
sequel to `nautilus-cache-replay-fidelity-fixes`). Tasks (WHAT-to-do steps) are produced by sdd-tasks.
Every behavioral change names the reproduction test that MUST fail on current code first
(REPRODUCE-WITH-TEST-FIRST).

FIDELITY is the gate (CLAUDE.md rule #1): backtest == live, deterministic, single sim-time source,
bit-exact. The Nautilus cache enforces it with ONE defense — the cache key — plus the defensive copy
that keeps an in-memory day of snapshots mutually isolated. This change closes two LATENT traps in
those two mechanisms before a future maintainer trips one. **No indicator pipeline value changes.**

> **Operator decision (GIVEN, design around it — REVISED):** the full cache rebuild takes **26+ HOURS**
> (not ~3h). Ramiro will run that rebuild HIMSELF, once, only after all bugs are fixed and he decides to
> start backtesting. Therefore this design takes the **A2-ONLY path**: implement the builders-use-
> `full_actor_plan()` guard (`assert_full_canonical_plan`) NOW, and **DEFER A1** (adding
> `actor_planner.py` to `code_hash`) as a follow-up to be folded into the operator's next rebuild — when
> the `code_hash` bump is free because a rebuild happens anyway. The A3 path (A1 + A2 together) is NOT
> taken here: it would needlessly couple a guard fix to a 26h cache invalidation.

---

## 1. Architecture approach

No new layers, no new modules. The change hardens two existing seams in `backend_nautilus/backtest/`:

- **Cache-key seam** (builders → `cache_build_core.py`) — add a shared guard in the parity module
  (`cache_build_core.py`) so both builders provably pass the full canonical plan. The companion change —
  extending the specific-files list so the actor *selection logic* (`actor_planner.py`) enters
  `code_hash` (A1) — is **DEFERRED** (see ADR-1); it is NOT implemented in this change because it would
  invalidate the existing 26h cache for a LATENT-only gap that A2's guard already neutralizes.
- **Defensive-copy seam** (`cache.py::snapshot_copy` write path + `nautilus_cache_evaluator.py::_feed_snapshot`
  read path) — both do an identical ONE-LEVEL copy today; generalize that copy to isolate nested
  mutable containers, and add a tripwire test that fails the instant any path mutates a nested value
  in place.

The guiding principle is the SAME one that created `cache_build_core.py` (Change #1's ADR-2): the two
cache builders — in-process facade `nautilus_cache.py::build_nautilus_cache` and CLI
`scripts/build_cache_nautilus.py::_build_chunk` — must behave identically on every shared seam. Both
already call `full_actor_plan()` (facade line 324, CLI line 211); the guard makes that invariant
enforced rather than coincidental.

### Verified current state (read before deciding)

- `_compute_hash_for_backend_nautilus()` (cache.py:136-174) hashes three indicator dirs
  (`indicators/{general,orderflow,technical}`) plus FOUR specific backtest-core files
  (`bar_snapshot_actor.py`, `engine_runner.py`, `registry/adapter.py`, `data/catalog_helpers.py`). It
  does NOT hash `actor_planner.py`.
- `_engine_order_hash()` (cache.py:100-122) hashes the `FULL_ACTOR_ORDER` tuple into a DISTINCT 6th
  filename segment. Actor-ORDER changes are already covered; this is NOT the gap.
- Both builders call `full_actor_plan()` (all 19 actors, no pruning) and pass it to
  `build_raw_actors_and_strategy(..., actor_plan=plan)`. The dependency-planning logic in
  `actor_planner.py` (`_actors_for_ref`, `IMPLICIT_CONTEXT_ACTORS`, `plan_for_strategies`) is therefore
  DORMANT in the cache path today — it never shapes the cached stream.
- `snapshot_copy()` (cache.py:289-315, write path) rebuilds the top-level dict and shallow-copies
  top-level `list`/`dict` containers. `_feed_snapshot()` (evaluator 268-276, read path) does the
  IDENTICAL one-level copy into each per-strategy registry.
- In **batch** evaluation (evaluator 530-557), `day_caches` is loaded ONCE and each snapshot's
  `values = _snapshot_values(snap)` returns `snap.values` directly; that SAME dict is fanned out to
  every strategy context in `ctx_map`. Nested mutable values (e.g. `bar_stats_4h_history`, a
  `list[dict]`) share their inner-dict references across all N strategies and across all snapshots of
  the day. This is the concrete bleed-through surface for Finding B.

---

## 2. Finding A — `code_hash` coverage for actor-selection logic (latent)

### Where
Guard (IMPLEMENTED HERE): `backend_nautilus/backtest/cache_build_core.py` (the parity module created in
Change #1) + both builder call sites. Hash gap (DEFERRED): `backend_nautilus/backtest/cache.py:136-174`
(`_compute_hash_for_backend_nautilus`), source `backend_nautilus/backtest/actor_planner.py`.

### Decision A1 — add `actor_planner.py` to the specific-files list (DEFERRED to operator's next rebuild)
**Not implemented in this change.** The intended change is to append
`project_root / "backend_nautilus" / "backtest" / "actor_planner.py"` to the specific-files loop
(cache.py:165-172), preserving the ADR-4 "specific files, not whole dirs" discipline. It is deferred for
two reasons:

1. **The gap is LATENT, and A2 closes the practical risk without it.** `actor_planner.py`'s selection
   logic (`_actors_for_ref`, `IMPLICIT_CONTEXT_ACTORS`, `plan_for_strategies`) only shapes the cached
   stream IF a dependency-aware (pruned) plan is ever wired into a cache builder. Both builders pass
   `full_actor_plan()` today, so the planning logic is DORMANT in the cache path. The A2 guard
   (`assert_full_canonical_plan`) makes that dormancy ENFORCED — any future pruned-plan wiring raises
   loudly at build time. With the path blocked, the `code_hash` gap can never be exercised, so closing
   it now buys no live safety.

2. **A1 would bump `code_hash` → invalidate the existing 26h cache for zero present benefit.** A bump
   makes every on-disk cache file stale. Per CLAUDE.md, a stale `code_hash` does NOT force an immediate
   rebuild — it produces a cache MISS that automatically falls back to full replay — but A2-only avoids
   invalidating the cache AT ALL. The operator (Ramiro) will run the full rebuild himself once all bugs
   are fixed and he decides to start backtesting; A1's bump should ride along with THAT rebuild, when it
   is free (the rebuild happens anyway).

**Deferred follow-up (record for the operator's rebuild):** at the next deliberate rebuild, append
`actor_planner.py` to `_compute_hash_for_backend_nautilus`'s specific-files list and rebuild in the same
pass. Rationale to apply then: `actor_planner.py` SELECTS which value-producing actors run, so it belongs
in the key on the same logic that `bar_snapshot_actor.py` does. Until then, A2's guard is the active
requirement that protects fidelity.

### Decision A2 — shared `assert_full_canonical_plan(plan)` guard (IMPLEMENTED: the active fix)
Add a pure, picklable-by-reference function to `cache_build_core.py` (same constraint as Change #1's
`finalize_engine` / `replay_one_day` — no heavy module-scope imports):

```python
# cache_build_core.py
def assert_full_canonical_plan(plan: Any) -> None:
    """Guard: the cache builders MUST drive the full canonical actor plan.

    The Nautilus indicator cache stores the FULL-CANONICAL stream (all 19 actors).
    If a future change wires a dependency-pruned plan into a cache builder, the
    planning logic in actor_planner.py would shape the cached stream — a move that
    REQUIRES a deliberate code_hash bump + rebuild. This guard fails loudly the
    moment a builder passes anything other than FULL_ACTOR_ORDER, so that wiring
    can never land silently and reuse a full-plan cache under different selection.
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

Both builders call it immediately after `plan = full_actor_plan()` and BEFORE passing the plan to
`build_raw_actors_and_strategy(...)`:
- Facade: `nautilus_cache.py` after line 324 (`plan = full_actor_plan()`), before line 358.
- CLI: `scripts/build_cache_nautilus.py` after line 211 (`plan = full_actor_plan()`), before line 284.

Placing the guard in `cache_build_core.py` (not duplicated in each builder) maximizes the facade/CLI
parity that is the entire reason the module exists — identical enforcement, single source. The error
type `CacheBuildPlanError` is a **LOCAL `RuntimeError` subclass declared at the top of
`cache_build_core.py`** — NOT a `cache.py::CacheContractError` subclass. This is deliberate: it keeps
`cache_build_core.py` stdlib-only / D1-compliant (no import back into `cache.py`, no new cross-module
edge at worker-spawn time). There is no "tasks pick the home" ambiguity: the home is
`cache_build_core.py`, the base is `RuntimeError`.

### `_engine_order_hash` stays — NO duplication to remove (RESOLVED)
`_engine_order_hash()` keeps its role as the dedicated 6th key segment covering actor *ORDER*. It is
UNTOUCHED by this change. A reorder of `FULL_ACTOR_ORDER` already moves `engine_order_hash` today, and
the A2 guard (a LIST comparison against `FULL_ACTOR_ORDER`) independently RAISES on a reordered plan —
intentional belt-and-suspenders. The two mechanisms differ in PURPOSE, not redundantly in coverage —
- `engine_order_hash` is a precise, operator-legible filename segment dedicated to order changes; it
  powers the named `CacheIntegrityError` message ("Actor registration order changed — delete and
  rebuild"). Keep it. There is nothing to deduplicate.
- `code_hash` is UNCHANGED in this A2-only change (no bump). Should the operator later apply the
  deferred A1 (add `actor_planner.py`), a reorder of the tuple literal would also move `code_hash`;
  that overlap is harmless (both → clean rebuild) but is a FUTURE property, not part of this change.

### Files that would join `code_hash` (deferred) vs. deliberately excluded (RESOLVED)
**Joins now:** NONE. This A2-only change does not modify `_compute_hash_for_backend_nautilus`. The
deferred A1 follow-up would add `actor_planner.py` — and ONLY `actor_planner.py` — at the operator's
next rebuild.

**Deliberately excluded (critical assessment per the task — also documents the A1 deferral boundary):**
| File | Excluded? | Reasoning |
|------|-----------|-----------|
| `cache_build_core.py` | **EXCLUDE** | Replay ORCHESTRATION (`replay_one_day` = `add_data`→`run`→`clear`, `chunk_with_warmup`, `finalize_engine`). It MOVES the value stream through the engine; it does not COMPUTE published values. The actors do. Hashing it invalidates the cache on warmup/chunking refactors with zero fidelity benefit. NOTE: `replay_one_day`'s `snapper.clear()` controls snapshot-CAPTURE timing and is intentionally EXCLUDED — changing it alters the cached stream WITHOUT auto-invalidation (accepted residual gap, see ADR-2; requires a manual rebuild). |
| `cache.py` | **EXCLUDE** | Storage + serialization layer (`save`, `load`, `_is_corrupt`, `snapshot_copy`). It PERSISTS and reads snapshots; it does not shape them. A `save()` refactor or a log tweak must not invalidate the cache. (Self-referential too: hashing the file that computes the hash is circular churn.) |
| `nautilus_cache.py` | **EXCLUDE** | In-process builder facade — orchestrates chunks/engine lifecycle, writes report metadata. Does not compute indicator values. |
| `simulator.py`, `metrics.py` | **EXCLUDE** | Already excluded by the existing docstring (ADR-4): they act on post-evaluation fills/PnL, downstream of the snapshot stream. Unchanged here. |

The line is precise and consistent with the existing ADR-4 principle: **`code_hash` captures
everything that SHAPES published indicator values.** Actors and the catalog/tick producers shape
values → hashed. Orchestration, storage, serialization, and post-eval PnL move/persist/consume values
→ NOT hashed. `actor_planner.py` is the file that would cross the line (deferred A1): it SELECTS which
value-producing actors run, so it shapes the stream the moment it is wired to a pruned plan — which is
exactly why A2's guard exists NOW to keep that wiring deliberate, making the A1 hash gap LATENT-only.

### code_hash / fidelity impact
- A2 (implemented): pure build-time guard — no value change, NO hash change, runs only at build start.
  The happy path (full plan) passes silently and is byte-identical. Existing 26h cache stays valid.
- A1 (deferred): when the operator later applies it, ONE deliberate `code_hash` bump rides along with
  the rebuild he is already running. Per CLAUDE.md a bump does NOT force an immediate rebuild — a
  mismatch is a cache MISS that auto-falls-back to full replay — so even the deferred bump is safe to
  land whenever. After that rebuild, every day is re-derived from the same actors/ticks → bit-exact to
  today's values (the bump invalidates files, it does NOT change indicator math).

### REPRODUCE-WITH-TEST-FIRST (Finding A)
Only the A2 guard is implemented here, so only A2 tests are RED-first in this change. The A1
membership/exclusion tests are DEFERRED with A1 (recorded for the operator's rebuild).
- **A2a (guard rejects pruned plan):** `assert_full_canonical_plan(plan_for_strategies([...]))` (a
  pruned plan with < 19 actors) raises `CacheBuildPlanError`. Pre-fix: no guard exists → no raise.
- **A2b (guard accepts full plan):** `assert_full_canonical_plan(full_actor_plan())` does NOT raise.
- **A2c (both builders invoke it — IN-PROCESS):** the CLI worker `_build_chunk` runs inside a
  `multiprocessing.Pool`, so monkeypatching `assert_full_canonical_plan` in the test process does NOT
  reach the worker. The test therefore exercises the GUARD CALL SITE DIRECTLY IN-PROCESS: construct a
  pruned/stub plan and call the same `assert_full_canonical_plan(plan)` that each builder calls,
  asserting it raises. For the facade (`nautilus_cache.py`, runs in-process), ALSO keep a spy test that
  monkeypatches the guard and asserts it is invoked before `build_raw_actors_and_strategy`. Do NOT rely
  on cross-process monkeypatching for the CLI path.
- **A2-reorder (belt-and-suspenders):** `assert_full_canonical_plan` on a plan whose `actors` equal
  `FULL_ACTOR_ORDER` but REORDERED RAISES (list comparison is order-sensitive) — encodes the intended
  overlap with `_engine_order_hash`.

#### Deferred A1 tests (record only — NOT implemented in this change)
- **A1a (membership + bytes-sensitivity):** when A1 lands, assert `actor_planner.py` is in the hash's
  specific-files set and that changing its bytes changes `_compute_hash_for_backend_nautilus()`. The
  optional `_code_hash_specific_files()` accessor extraction only serves these tests; if A1 stays
  deferred, the extraction is NOT required by this change.
- **A1b (exclusion guard):** when A1 lands, assert `cache_build_core.py`, `cache.py`,
  `nautilus_cache.py`, `simulator.py`, `metrics.py` are NOT in the specific-files set.

---

## 3. Finding B — `snapshot_copy` one-level copy allows nested-mutation bleed-through (latent)

### Where
- Write path: `cache.py::snapshot_copy` (289-315), consumed by `CacheWriter.snapshot` (333-339) which
  accumulates a whole day in memory before one `save()`.
- Read path: `nautilus_cache_evaluator.py::_feed_snapshot` (268-276) — IDENTICAL one-level copy into
  each per-strategy registry; in batch the SAME `snap.values` is fanned out to N contexts (553-557).

### The decision space (B1 / B2 / B3) and the recommended hybrid

The project is fidelity-first; the prompt directs: prefer correctness if the perf cost is acceptable
in the cache-replay path. Two cost regimes matter and they are DIFFERENT:
- **Write path** (`snapshot_copy`): runs only during cache BUILD (~288 5m-bar snapshots/day, run by
  the operator as part of his deliberate 26h+ full rebuild). Copy cost here is negligible relative to
  the engine replay.
- **Read path** (`_feed_snapshot`): runs during SCREENING — the hot path (e.g. 1000 strategies × ~288
  snapshots × ~180 days). This is where a naive full `deepcopy` of every value would hurt, and why the
  read-path copy MUST be benchmark-gated before merge (see §3 benchmark below).

**Key insight that resolves the perf-vs-correctness tension:** in Python, *immutable* leaves
(`int`, `float`, `str`, `bool`, `None`, tuples of immutables) NEVER need copying — sharing them is
safe because they cannot be mutated in place. Only *mutable containers* (`list`, `dict`, `set`) can
bleed. A FULL `deepcopy` (B3) wastes work duplicating ~900 immutable scalar leaves every snapshot ×
every strategy. The minimal correct copy is a **container-only recursive isolation**: descend through
`list`/`dict`/`set`, rebuild each container node, and reference immutable leaves as-is. This yields
B3's correctness (no mutable object shared across snapshots or sibling strategies) at a fraction of
B3's cost, and — unlike B1 — needs NO enumerated key allow-list (so it cannot suffer allow-list drift
as new nested history keys appear).

**DECISION (benchmark-revised) — container-recursive isolation on the WRITE path ONLY; READ path keeps the one-level copy.**

The original recommendation applied `isolate_containers` at BOTH sites. The MANDATORY pre-merge
benchmark (below) DISPROVED that for the read path: deep recursion on `_feed_snapshot` added ~20h of
overhead to a full screening run (17x the one-level copy cost). The benchmark gate did its job and
forced the scope correction:
- `snapshot_copy` (write path) — uses `isolate_containers(value)`, recursively rebuilding
  `dict`/`list`/`set`/`tuple` and returning immutable leaves unchanged. This is where the bleed is
  REAL: during cache BUILD the actors mutate `*_history` containers in-place between snapshots of the
  same day, so a later mutation would corrupt an earlier captured snapshot without isolation. The write
  path runs once per snapshot per build (~51.8k copies for 6 months) — its cost is negligible (~1.3 min
  inside a multi-hour build).
- `_feed_snapshot` (read path) — KEEPS the cheap one-level copy (the pre-change baseline). This is the
  SCREENING hot path (~1000 strategies × ~288 snapshots/day × ~180 days = ~51.8M copies). The nested
  bleed is NOT reachable here: cache evaluation is READ-ONLY over the registry (strategies call
  `registry.get`; actors do not run during cache eval), so no nested container is mutated in-place. Deep
  isolation would buy zero fidelity here at a ~20h cost — rejected.

- The **B2 tripwire test** encodes the "no nested in-place mutation" invariant against the
  `isolate_containers` helper directly (including the tuple-wrapping-a-dict case that proves tuple
  recursion) and the write-path `snapshot_copy`. It FAILS on a one-level copy for a genuinely nested
  mutation — proving the trap is real where it applies (the write path).

This delivers B3's correctness on the write path (covers all nested keys generically, no allow-list)
while keeping the read hot path at baseline cost. It is the fidelity-first AND screening-first choice.

#### MANDATORY pre-merge benchmark (read-path hot path)
`isolate_containers` replaces a one-level copy on `_feed_snapshot`, which runs ~1000 strategies × ~288
snapshots/day × ~180 days during screening. Before merge, benchmark `_feed_snapshot` with
`isolate_containers` vs the current one-level copy on a REALISTIC batch (e.g. 100 strategies × 10 days)
including the real nested shapes (`bar_stats_*_history` `list[dict]`). Gate the change on NO
unacceptable regression. Any earlier "measured-acceptable" phrasing is downgraded to
"benchmark-gated before merge" — the number must be produced, not assumed.

#### Why not the alternatives (recorded for the ADR)
- **B1 (enumerated `*_history` allow-list):** rejected as the primary — allow-list drift is a silent
  fidelity risk exactly of the kind this change exists to kill. (Its INTENT — copy nested histories —
  is fully delivered by `isolate_containers`, generically.)
- **B2 alone (tripwire only):** insufficient as the sole fix here. It catches a regression but does NOT
  prevent the bug; given the operator's fidelity-first posture and the benchmark-gated cost of the
  container-recursive copy, active prevention is warranted. B2 is RETAINED as the invariant guard.
- **B3 (full `deepcopy`):** correct but needlessly expensive on the read hot path (copies ~900
  immutable leaves per snapshot per strategy). `isolate_containers` is strictly dominant: same
  correctness, only container nodes reallocated.

### Happy-path bit-exactness (RESOLVED — confirmed)
`isolate_containers` produces a structurally-EQUAL copy (`==` holds; same scalars, same nesting). No
published value changes. No current actor mutates a nested value in place, so observable behavior is
identical to today — the helper merely makes the isolation that the docstring already CLAIMS actually
hold one level deeper. It touches only the read/write defensive-copy path; it is NOT part of any cache
key, so `code_hash`/`actor_plan_hash`/`engine_order_hash` are unchanged and existing cache stays valid
under Finding B. This A2-only change triggers NO rebuild at all (A1's bump is deferred to the
operator's next deliberate rebuild). Determinism tests are unaffected by construction.

### Edge cases for `isolate_containers` (for tasks)
- Cycles: registry snapshots are acyclic JSON-shaped data (scalars, lists, dicts of histories). A plain
  recursion is sufficient; do NOT add `memo`/cycle handling (it would be dead complexity). Tasks add a
  comment asserting the acyclic precondition.
- `tuple`: a tuple is immutable at the TOP level but can WRAP a mutable (e.g. `({"k": v},)`). If the
  helper passes a tuple straight through, that inner dict is shared across batch strategies — the exact
  bleed-through Finding B kills. Therefore `isolate_containers` MUST RECURSE INTO TUPLES and return a
  NEW tuple of isolated elements: `if isinstance(value, tuple): return tuple(isolate_containers(v) for v in value)`.
  A tuple of pure immutables rebuilds to an equal tuple (cheap, harmless); a tuple wrapping a mutable is
  correctly isolated. Tasks add a B2 tripwire case for the tuple-wrapping-a-dict shape `({"k": v},)`
  (not just `list[dict]`).
- Non-copyable / exotic objects: pass through by reference (same as today's `else value`). The registry
  only stores plain data; if an exotic object ever appears, the tripwire/`dropped_values` path already
  exists in `_feed_snapshot` (try/except) to absorb it.

### REPRODUCE-WITH-TEST-FIRST (Finding B)
- **B-write:** capture snapshot S1 from a store containing `bar_stats_4h_history = [{"close": 100}]`;
  capture S2 later after the actor's history list has grown; then mutate a nested dict inside S2's
  history IN PLACE; assert S1's nested dict is unaffected. Pre-fix (one-level copy) the inner dict is
  shared → S1 is corrupted → test FAILS, proving the trap.
- **B-read (batch sibling isolation):** feed one shared `values` dict (with a nested `list[dict]`) to
  two strategy contexts via `_feed_snapshot`; mutate the nested dict held by context A's registry in
  place; assert context B's registry copy is unaffected. Pre-fix it bleeds → FAILS.
- **B-tuple (tuple-wrapping-a-dict isolation):** feed a `values` dict containing a tuple that wraps a
  mutable, e.g. `{"wrapped": ({"k": 1},)}`, to two contexts; mutate context A's
  `registry["wrapped"][0]["k"] = 999` in place; assert context B's copy still reads `1`. Pre-fix (tuple
  passed through by reference) the inner dict is shared → FAILS, proving the tuple-recursion need.
- **B-bitexact (no-regression):** assert `isolate_containers(store) == store` and that a full
  build→load→evaluate over a fixture day yields identical published values vs. the one-level baseline
  on data where nothing is mutated in place (happy path unchanged).

---

## 4. Components & data flow (unchanged shape)

```
build_nautilus_cache (facade)            _build_chunk (CLI, mp.Pool worker)
        │                                          │
   plan = full_actor_plan()                  plan = full_actor_plan()
        │                                          │
   assert_full_canonical_plan(plan) ◄── NEW shared guard (cache_build_core, A2) ──► assert_full_canonical_plan(plan)
        │                                          │
   build_raw_actors_and_strategy(actor_plan=plan)  (both)
        │                                          │
   replay → CacheWriter.snapshot()  ── snapshot_copy = isolate_containers (B) ──►  RegistrySnapshot
        │                                          │
   CacheStorage.save(DayCache)  →  *.pkl.gz   (filename code_hash UNCHANGED — no bump in this change)
        │
   load_range_strict() ─────────────────────────► DayCache.snapshots
        │
   evaluate / batch_evaluate:
     _snapshot_values(snap) → snap.values (shared across N strategies in batch)
        │
     _feed_snapshot(ctx, values) ── per-value copy = isolate_containers (B) ──► per-strategy registry
```

Cache-key segments are UNCHANGED by this change: `date · symbol · code_hash · actor_plan_hash ·
execution_mode · engine_order_hash`. No segment moves — A2 is a build-time guard and B is a
defensive-copy refinement, neither enters the key (the deferred A1 would later move `code_hash`, but it
is not part of this change). No signatures change across the `mp.Pool` pickling boundary;
`assert_full_canonical_plan` and `isolate_containers` are pure module-level functions
(picklable-by-reference, consistent with the `cache_build_core` D1 constraint). NOTE: `cache_verify.py`
also calls `full_actor_plan()` but is a READ-ONLY spot-check that writes no cache, so the guard is
deliberately OMITTED there.

---

## 5. ADR-style decisions

### ADR-1 — A2-only: add a builder full-plan guard NOW; DEFER adding `actor_planner.py` to `code_hash`
- **Decision:** implement A2 only. Add a shared `assert_full_canonical_plan(plan)` guard in
  `cache_build_core.py`, called by both builders after `plan = full_actor_plan()`. Do NOT bump
  `code_hash` in this change. DEFER A1 (appending `actor_planner.py` to
  `_compute_hash_for_backend_nautilus`) to the operator's NEXT deliberate rebuild, when the bump is free.
- **Rationale:** the `code_hash` gap is LATENT — `actor_planner.py`'s selection logic only shapes the
  cached stream IF a dependency-aware (pruned) plan is wired into a builder. Both builders pass
  `full_actor_plan()` today, and the A2 guard makes that path raise loudly the instant anyone tries to
  wire a pruned plan. With the path blocked, the hash gap can never be exercised, so A2 closes the
  PRACTICAL risk WITHOUT invalidating the existing 26h cache. (A bump would not force an immediate
  rebuild either — per CLAUDE.md a `code_hash` mismatch is a cache MISS that auto-falls-back to full
  replay — but A2-only avoids invalidation ENTIRELY.) The full rebuild takes 26h+; the operator (Ramiro)
  runs it himself, once, only after all bugs are fixed and he decides to backtest — NOT as part of this
  change's merge.
- **Deferred follow-up (A1 + bump):** at the operator's next deliberate rebuild, append
  `actor_planner.py` to `_compute_hash_for_backend_nautilus`'s specific-files list and rebuild in the
  same pass. Rationale to apply then: `actor_planner.py` SELECTS which value-producing actors run, so it
  belongs in the key on the same logic that `bar_snapshot_actor.py` does. The optional
  `_code_hash_specific_files()` accessor extraction serves only this follow-up's tests.
- **Rejected:** A3 (bump now — A1 + A2 together) — rejected because it couples a guard fix to a 26h
  cache invalidation for a LATENT-only gap that the guard already neutralizes. A1-alone — leaves a
  future dep-plan wiring without a loud build-time stop and still forces the rebuild now.

### ADR-2 — `code_hash` is UNCHANGED here; the deferred A1 would add ONLY `actor_planner.py`
- **Decision:** do not modify `_compute_hash_for_backend_nautilus` in this change. The deferred A1
  follow-up would join ONLY `actor_planner.py`; it would still deliberately exclude `cache_build_core.py`,
  `cache.py`, `nautilus_cache.py` (plus the existing `simulator.py`/`metrics.py`).
- **Rationale:** `code_hash` must capture everything that SHAPES published values and nothing that
  merely moves/persists/consumes them. Hashing orchestration/storage invalidates the cache on unrelated
  churn (warmup refactor, `save()` tweak, logging) with zero fidelity benefit — consistent with the
  existing ADR-4 "specific files, not whole dirs" discipline. RESIDUAL GAP (accepted): `replay_one_day`'s
  `snapper.clear()` lives in `cache_build_core.py` and controls snapshot-CAPTURE timing; it is
  intentionally EXCLUDED from `code_hash`, so changing it alters the cached stream WITHOUT
  auto-invalidation. This is an accepted residual gap that requires a manual rebuild if ever touched.
- **Rejected:** hashing the cache-build/storage trio — unnecessary churn, no fidelity gain, and
  self-referential (cache.py hashing itself).

### ADR-3 — Guard lives in `cache_build_core.py` (shared), not duplicated per builder
- **Decision:** one `assert_full_canonical_plan` in the parity module, called by facade and CLI.
- **Rationale:** maximizes the facade/CLI parity that is the reason `cache_build_core` exists (mirrors
  `replay_one_day` / `finalize_engine`); single enforcement point.
- **Rejected:** per-builder inline assertion — reintroduces the drift the parity module exists to kill.

### ADR-4 — Keep `_engine_order_hash` as the dedicated actor-ORDER segment (untouched)
- **Decision:** retain `_engine_order_hash` unchanged. A reorder of `FULL_ACTOR_ORDER` moves
  `engine_order_hash` (today's behavior) AND independently RAISES the A2 guard (list comparison) —
  intentional belt-and-suspenders.
- **Rationale:** the segment is the precise, operator-legible filename signal driving
  `CacheIntegrityError`; the A2 guard is a build-time stop. They differ in PURPOSE and reinforce, not
  duplicate, each other.
- **Rejected:** removing `_engine_order_hash` — would lose the named integrity error and the per-order
  filename signal. (No A1-driven overlap exists in this change since A1 is deferred.)

### ADR-5 — Finding B: container-recursive isolation copy + B2 tripwire (hybrid), at both sites
- **Decision:** replace the one-level copy with a shared `isolate_containers` (recurse `dict`/`list`/
  `set` AND `tuple`, pass immutable scalars through) used by `snapshot_copy` (write) and `_feed_snapshot`
  (read), plus a B2 nested-mutation tripwire test covering write-path, batch-sibling, AND
  tuple-wrapping-a-dict isolation. The read-path copy is benchmark-gated before merge.
- **Rationale:** delivers B3's correctness at near-B1 cost by never copying immutable leaves; removes
  B1's allow-list drift (generic, no enumeration); B2 encodes the invariant as an executable guard.
  Tuple recursion is required because a tuple can wrap a mutable (`({"k": v},)`) and pass-through would
  share it across batch strategies. Fidelity-first with benchmark-gated cost; the read hot path stays
  cheap.
- **Rejected:** B1 alone (allow-list drift), B2 alone (catches but does not prevent), B3 full deepcopy
  (copies ~900 immutable leaves needlessly on the screening hot path).

### ADR-6 — No `code_hash` bump for Finding B (and none for the whole change)
- **Decision:** the copy hardening does NOT enter any cache key. Neither does the A2 guard. This change
  triggers NO rebuild.
- **Rationale:** B is read/write defensive-copy code that produces structurally-equal data; A2 is a
  build-time guard. Published values are unchanged, so the existing 26h cache stays valid. (The deferred
  A1 is the only future `code_hash` bump, and it rides the operator's next rebuild.)
- **Rejected:** treating the copy as value-shaping — it is not; it isolates references, identical data.

---

## 6. Test plan (new files for sdd-tasks)

Test command:
`C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/`

Strict TDD is ENABLED for `backend_nautilus/`. Each behavioral change is REPRODUCE-WITH-TEST-FIRST.

- `backend_nautilus/tests/test_cache_builder_full_plan_guard.py` — A2a (pruned plan raises
  `CacheBuildPlanError`), A2b (full plan passes), A2c (guard call site exercised IN-PROCESS for the CLI
  path + facade spy invoked before `build_raw_actors_and_strategy`), A2-reorder (reordered full plan
  RAISES — list comparison, order-sensitive).
- `backend_nautilus/tests/test_snapshot_copy_nested_isolation.py` — B-write (nested mutation in a later
  snapshot does not corrupt an earlier one), B-read (batch sibling context isolation), B-tuple
  (tuple-wrapping-a-dict isolation), B-bitexact (`isolate_containers(store) == store` and happy-path
  published values unchanged). The mutation cases MUST FAIL on current one-level-copy code before the
  helper lands.
- Pre-merge benchmark (not a pytest gate, a measured number): `_feed_snapshot` with `isolate_containers`
  vs the current one-level copy on ~100 strategies × 10 days incl. `bar_stats_*_history` shapes; record
  the result and confirm no unacceptable regression before merge.

(DEFERRED with A1, NOT in this change: `test_cache_code_hash_actor_planner.py` — A1a membership +
bytes-sensitivity, A1b exclusion guard. Recorded for the operator's rebuild.)

Existing suites that MUST stay green (determinism/parity/integrity gates): the cache build/parity
tests, the `replay_one_day` / `chunk_with_warmup` / S2 actor-order CI gate, and Change #1's
warmup-metadata / `_is_corrupt` / shutdown / tick-accounting tests. No indicator value changes and NO
`code_hash` bump, so determinism is unaffected and the existing 26h cache stays valid — this change
triggers NO rebuild.

---

## 7. Risks & mitigations (architectural)

1. **NO cache invalidation in this change:** A2-only + Finding B do not touch any cache key, so the
   existing 26h cache stays valid and this change triggers NO rebuild. The deferred A1 bump is the only
   future invalidation, and it rides the operator's next deliberate 26h+ rebuild (run by Ramiro himself,
   after all bugs are fixed). Even then, per CLAUDE.md a stale `code_hash` is a cache MISS that
   auto-falls-back to full replay — it never forces an immediate rebuild.
2. **Guard behavior on a reordered plan (A2):** `assert_full_canonical_plan` compares
   `plan.actors != list(FULL_ACTOR_ORDER)` as an ORDER-SENSITIVE LIST comparison. A reordered full plan
   correctly RAISES the guard — this is intentional belt-and-suspenders with `_engine_order_hash`, NOT
   a false-positive to avoid. The guard must stay a LIST comparison; do NOT relax it to `set()`
   equality (that would silently accept a reordered plan and defeat the order protection). Only the
   exact canonical `list(FULL_ACTOR_ORDER)` passes.
3. **Read-path perf (B):** `isolate_containers` on the screening hot path. Mitigation: container-only
   recursion (no scalar copying); cost is BENCHMARK-GATED before merge (see §3 mandatory benchmark) —
   the regression number must be measured, not assumed. If the benchmark flags an unacceptable
   regression, the read-path copy is gated/optimized before merge; the write-path copy is build-only.
4. **Exotic value types (B):** non-`dict`/`list`/`set`/`tuple` objects pass through by reference
   (today's behavior). Mitigation: the registry stores plain JSON-shaped data; `_feed_snapshot`'s
   existing `dropped_values` try/except absorbs anything exotic.

### Assumptions requiring validation in tasks/apply
- `cache_build_core.py` is the correct shared home and is import-clean for `assert_full_canonical_plan`
  (verify it can import `FULL_ACTOR_ORDER` without a cycle — `actor_planner` imports only
  `signals.models`, so no cycle expected). `CacheBuildPlanError` is a LOCAL `RuntimeError` subclass in
  that file — no import edge back into `cache.py`.
- The read-path benchmark produces an acceptable number before merge (mandatory gate).
- Registry snapshot values are acyclic (no `memo` needed in `isolate_containers`). Verify against the
  actual `*_history` shapes when writing the tripwire fixture.
- (Deferred A1 only) the optional `_code_hash_specific_files()` accessor can be extracted without
  changing the digest for the current file set; validate at the operator's rebuild, not in this change.
