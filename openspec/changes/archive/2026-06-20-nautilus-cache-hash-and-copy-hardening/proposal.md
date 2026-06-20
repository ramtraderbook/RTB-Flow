# Proposal: nautilus-cache-hash-and-copy-hardening

> **Engine affected:** CANÓNICO (`backend_nautilus/`). LEGACY (`backend/`) is NOT touched.
> **Predecessor:** This is Change #2 of 2, the sequel to `nautilus-cache-replay-fidelity-fixes`
> (already implemented, WU1-WU5). Change #1 fixed the ACTIVE bugs (warmup_days metadata inversion,
> builder shutdown parity, `_is_corrupt` snapshot-structure validation, tick accounting) and was
> deliberately scoped to NOT invalidate the on-disk cache. This change addresses the Tier 3 findings
> that were deferred precisely because the main one MAY invalidate the cache and force a ~3h rebuild.
> **Fidelity impact:** Both findings are LATENT (not active bugs today). They are pre-armed traps that
> would silently break the inviolable fidelity rule the moment a future change trips them.

## Intent

### The problem (WHY now)

CLAUDE.md states the inviolable rule of this project: *FIDELITY backtest ↔ live is INVIOLABLE; the
backtester must be DETERMINISTIC (same code + data + config → bit-exact metrics). If the backtester
lies, everything else is smoke.* The Nautilus indicator cache enforces this rule with a single
defense: the **cache key**. A day is served from disk only when its full key
(`code_hash` + `actor_plan_hash` + `execution_mode` + `engine_order_hash` + symbol + date) exactly
matches the current context. The key's job is to capture EVERYTHING that affects the published
indicator stream. If something that shapes the snapshots is NOT in the key, a stale cache is silently
served as fresh — a silent fidelity break, the exact failure mode the rule exists to prevent.

The same dual-judge "Judgment Day" adversarial review that produced Change #1 surfaced two Tier 3
findings. Neither is an active bug TODAY — both are latent. They were deferred from Change #1 because
the principal remediation for Finding A bumps `code_hash`, which invalidates the entire on-disk cache
and forces a one-time ~3h rebuild of 6 months of data. That cost, not the severity, is why they were
split out. This change exists to close those latent traps as cheap insurance before a future
maintainer trips one and ships an illusory edge to paper/real capital.

### What success looks like

- The cache key provably captures the actor dependency-planning logic that determines WHICH actors
  produce the cached stream — not just the actor ORDER. A future change that wires the cache to a
  dependency-aware plan can no longer silently reuse a cache built under different selection logic.
- `snapshot_copy` is provably isolated against nested-mutation bleed-through, OR a CI guard makes it
  IMPOSSIBLE for a future actor to mutate a nested history value in place without a test failing.
- The cache-invalidation cost decision is made EXPLICITLY by the operator (Ramiro), not silently
  absorbed: either accept one ~3h rebuild now to close Finding A's hash gap, or guard-without-bump
  and document the residual gap.
- Determinism and backtest↔live fidelity remain bit-exact. No indicator pipeline values change.

This is a **cache-key-integrity + defensive-copy hardening** change, not a feature.

## Scope

Two VERIFIED latent findings, both rooted in `backend_nautilus/backtest/cache.py`.

### Finding A — `code_hash` coverage gap for actor dependency-planning logic (latent)

- **Files:** `backend_nautilus/backtest/cache.py` — `_compute_hash_for_backend_nautilus()` (lines
  ~136-174) and `_code_hash()` (~125). Source of the gap: `backend_nautilus/backtest/actor_planner.py`.
- **Current state (verified by reading):** `code_hash` hashes the indicator directories
  (`indicators/{general,orderflow,technical}`) plus FOUR specific backtest-core files
  (`bar_snapshot_actor.py`, `engine_runner.py`, `registry/adapter.py`, `data/catalog_helpers.py`).
  It does NOT hash `actor_planner.py`.
- **Nuance (critical — what IS already protected):** the actor-name ORDER is NOT part of this gap.
  `FULL_ACTOR_ORDER` is covered SEPARATELY by `_engine_order_hash()` (lines ~100-122, sha256 over the
  `FULL_ACTOR_ORDER` tuple), which is a distinct 6th key segment baked into the cache filename. Any
  reorder already changes the filename → MISS → auto-rebuild. So reordering FootprintActor before
  LevelRejectionActor is fully protected TODAY.
- **The actual gap:** the dependency-planning LOGIC in `actor_planner.py` — `_actors_for_ref()`
  (the indicator→actor prefix map, lines ~247-300), `IMPLICIT_CONTEXT_ACTORS` (lines ~66-74), and
  `plan_for_strategies()` (the dependency-plan builder, lines ~185-239) — is NOT in any hash segment.
  It is **dormant** because both cache builders always call `full_actor_plan()` (all 19 actors, no
  selection), so the planning logic never influences the cached stream today.
- **The latent trap:** if a future change wires the cache builder to a dependency-aware plan (the
  whole reason `actor_planner.py` exists — to prune actors per strategy), a bug in `_actors_for_ref()`
  (e.g. a wrong prefix that drops an implicit context actor) would change WHICH actors run and thus
  the published values — but `code_hash` would NOT change, so existing caches would be silently
  reused as fresh. A fidelity break with zero signal. This is a trap pre-armed for the next person.
- **Reviewers also flagged** `cache_build_core.py`, `cache.py`, and `nautilus_cache.py` as not in
  `code_hash`. **Assessment (recommend NOT hashing these):** the cache stores raw indicator-actor
  registry snapshots. Replay orchestration (`replay_one_day()` does `add_data` → `run` → `clear`)
  and the storage/serialization layer (`cache.py`, `nautilus_cache.py`) do not change PUBLISHED
  indicator values — they move and persist them. Hashing them would invalidate the cache on unrelated
  churn (a log tweak, a refactor of `save()`) with no fidelity benefit. This is consistent with the
  ADR-4 principle already documented in `_compute_hash_for_backend_nautilus`'s docstring ("add
  specific files, not whole dirs"; `simulator.py`/`metrics.py` stay excluded because they act on
  post-evaluation fills, not the snapshot stream). `actor_planner.py` is categorically different: it
  selects WHICH value-producing actors run, so it belongs in the key on the same logic that
  `bar_snapshot_actor.py` does.

**Options for Finding A (RECOMMEND a hybrid — see Open Questions for the cost gate):**

- **A1 — Add `actor_planner.py` to `code_hash` now.** Closes the gap unconditionally. **BUMPS
  `code_hash` → invalidates the entire on-disk cache → one-time ~3h rebuild of 6 months.** Maximum
  safety, immediate cost.
- **A2 — Guard-without-bump: assert the cache builder uses `full_actor_plan()`.** Add a build-time
  assertion / CI test that FAILS if a builder ever passes a non-full plan to the cache, plus a code
  comment marking the gap. Costs NO rebuild today; the protection activates exactly when the trap
  would otherwise be sprung (someone wires a dep-plan). Defers the hash bump to that future change,
  where the rebuild is unavoidable anyway. **RECOMMENDED as the default** because it pays zero cost
  now while making the silent failure impossible, and the eventual dep-plan change MUST rebuild
  regardless.
- **A3 — Do both:** add `actor_planner.py` to `code_hash` AND the builder-plan assertion. Belt and
  suspenders; still costs the ~3h rebuild now.

The choice between A1/A3 (rebuild now) and A2 (guard now, hash later) is the operator cost decision
flagged as an Open Question below.

### Finding B — `snapshot_copy` shallow one-level copy allows nested-mutation bleed-through (latent)

- **Files:** `backend_nautilus/backtest/cache.py` — `snapshot_copy()` (lines ~289-315) and its
  consumption in `nautilus_cache_evaluator.py` (`_snapshot_values()` returns `snap.values` directly,
  line ~142).
- **Current state (verified):** `snapshot_copy` does a ONE-LEVEL defensive copy — it rebuilds the
  top-level dict and shallow-copies top-level `list`/`dict` containers (`list(value)` / `dict(value)`).
  Doubly-nested mutable values — e.g. `bar_stats_4h_history`, a `list[dict]` — share their inner-dict
  references across every snapshot captured that day, and across every strategy in a batch (the same
  `values` dict is handed to N strategy contexts).
- **The latent trap:** if any future actor or consumer mutates a nested dict in place (e.g. updates a
  field inside an entry of `bar_stats_4h_history` after publishing it), that mutation bleeds
  retroactively into earlier snapshots AND across sibling strategies in a batch — silently corrupting
  their inputs. A fidelity break that no test would catch.
- **Why it's latent today:** the `snapshot_copy` docstring (lines ~298-306) documents this as an
  ACCEPTED tradeoff: no current actor mutates a nested history value in place — actors always build
  fresh objects on each publish. A full `deepcopy` was rejected as needlessly expensive (~900+ keys ×
  N snapshots per bar). So the gap is real but currently un-triggered.

**Options for Finding B (RECOMMEND B2):**

- **B1 — Deep-copy the known nested keys only.** Recurse one extra level for the enumerated
  `*_history` keys that are `list[dict]` (e.g. `bar_stats_4h_history`). Cheap, targeted, but requires
  maintaining a key allow-list that can silently fall out of date as new nested keys appear. Does NOT
  bump `code_hash` (pure read-path defensive copy; published values unchanged).
- **B2 — CI guard / mutation-isolation test.** Add a test that captures a snapshot, mutates a nested
  history entry in a later snapshot, and asserts the earlier snapshot is unaffected — i.e. a test that
  FAILS the moment any path introduces in-place nested mutation. Keep the cheap one-level copy.
  **RECOMMENDED:** it directly encodes the docstring's accepted-tradeoff assumption as an executable
  invariant, costs no per-bar performance, and breaks loudly the instant the assumption is violated —
  exactly when protection is needed. Does NOT bump `code_hash`.
- **B3 — Full `deepcopy`.** Unconditionally correct, but measure the per-bar cost (~900+ keys × N
  snapshots). Likely too expensive for the screening hot path; only adopt if B1/B2 prove insufficient
  AND the measured cost is acceptable. Does NOT bump `code_hash`.

## Non-Goals (explicit)

- Do NOT change any indicator pipeline values. Indicator math is entirely out of scope.
- Do NOT wire the cache to a dependency-aware actor plan. This change HARDENS the key/copy against
  that future move; it does not make the move.
- Do NOT hash `cache_build_core.py`, `cache.py`, `nautilus_cache.py`, `simulator.py`, or `metrics.py`
  into `code_hash` (assessed above as unnecessary churn with no fidelity benefit).
- Do NOT break determinism or backtest↔live fidelity. Every touched path remains bit-exact.
- Do NOT touch the LEGACY `backend/` engine.

## Approach (high level)

1. **Finding A** — pending the operator cost decision (see Open Questions):
   - If A2 (recommended default): add a build-time/CI assertion that the cache builders use
     `full_actor_plan()`, plus a tracking comment in `_compute_hash_for_backend_nautilus` documenting
     that `actor_planner.py` must enter `code_hash` the moment a dep-plan is wired. NO `code_hash` bump.
   - If A1/A3: add `actor_planner.py` to the `_compute_hash_for_backend_nautilus` file list (keeping
     the ADR-4 specific-files discipline). This BUMPS `code_hash` and requires a one-time ~3h rebuild.
2. **Finding B** — implement B2 (recommended): a nested-mutation isolation test that fails if any
   future path mutates a nested history value in place. Optionally pair with B1 (targeted nested copy
   of enumerated `*_history` keys) if the operator prefers active prevention over a tripwire. Neither
   bumps `code_hash`.

Each behavioral change is gated by a REPRODUCE-WITH-TEST-FIRST step. Strict TDD is active for all
`backend_nautilus/` work.

## Affected files

- `backend_nautilus/backtest/cache.py` (Finding A `_compute_hash_for_backend_nautilus`; Finding B
  `snapshot_copy`)
- `backend_nautilus/backtest/nautilus_cache_evaluator.py` (Finding B — verify `_snapshot_values`
  consumption; companion change only if B1 is chosen)
- `backend_nautilus/backtest/actor_planner.py` (Finding A — read-only source of the gap; no change
  unless A2's builder-plan assertion lives here)
- New/updated tests under `backend_nautilus/tests/`

## Risks / impact

1. **CACHE INVALIDATION (Finding A, options A1/A3 only).** Adding `actor_planner.py` to `code_hash`
   changes the current hash once → every on-disk cache file is treated as stale → a one-time ~3h
   rebuild of 6 months. This is the entire reason the finding was deferred from Change #1. Mitigation:
   operator decides explicitly (Open Question). Option A2 carries NO rebuild.
2. **NO-BUMP PATHS (Finding A option A2, all of Finding B).** The builder-plan assertion and all
   Finding B options are pure guard/read-path defensive code; they do NOT change published values and
   do NOT bump `code_hash`, so existing cache stays valid (no rebuild).
3. **ALLOW-LIST DRIFT (Finding B option B1).** A targeted nested-copy allow-list can silently fall
   behind new nested keys. Mitigation: prefer B2 (tripwire) which needs no enumeration, or pair B1
   WITH B2 so the test catches any uncovered key.
4. **FALSE SENSE OF SAFETY (Finding A option A2).** A build-time assertion only fires when a builder
   actually passes a non-full plan; it does not protect against more exotic future wiring. Mitigation:
   document the residual gap and the trigger condition (dep-plan wiring → must add `actor_planner.py`
   to `code_hash` AND rebuild) directly in the code.

## Open questions (require operator decision BEFORE sdd-design)

- **CACHE-INVALIDATION COST GATE (blocking).** Does Ramiro accept a one-time ~3h rebuild of 6 months
  NOW to close Finding A's hash gap unconditionally (A1/A3), or guard-without-bump (A2) and defer the
  hash bump to the future change that actually wires a dependency-aware plan (where the rebuild is
  unavoidable regardless)? **Recommendation: A2** — zero cost now, makes the silent failure
  impossible, and the eventual dep-plan change must rebuild anyway. This decision MUST be made before
  design.
- **Finding B prevention vs. tripwire.** Adopt B2 (mutation-isolation test, recommended) alone, or
  pair it with B1 (targeted nested copy of `*_history` keys) for active prevention? B3 (full deepcopy)
  only if a measured per-bar cost proves acceptable.

## Testing

- **Strict TDD is ENABLED for `backend_nautilus/`.**
- **Test command:** `C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/`
- New tests MUST cover:
  - **Finding A (option A1/A3):** modifying `actor_planner.py` changes
    `_compute_hash_for_backend_nautilus()` (the chosen file is included in the hash); unrelated files
    that were assessed OUT (`cache.py` storage layer, `nautilus_cache.py`) do NOT need to change it.
  - **Finding A (option A2):** a builder that passes a non-`full_actor_plan()` plan to the cache fails
    the build-time/CI assertion; the canonical full-plan builder passes.
  - **Finding B:** a nested-mutation isolation test — capture a snapshot, mutate a nested
    `bar_stats_4h_history` entry on a later snapshot (or across two batch strategy contexts), assert
    the earlier snapshot / sibling context is unaffected. Pre-fix (one-level copy) this MUST fail for
    a genuinely nested in-place mutation, proving the trap is real before any hardening lands.
