# Proposal: Unify Nautilus cache-build implementations into one source of truth

**Change:** `nautilus-unify-cache-build-implementations`
**Project:** rtb-flow-v1.0
**Phase:** proposal
**Artifact store:** hybrid (engram + openspec)

---

## Problem statement

The Nautilus cache-build pipeline has **two parallel implementations** of the same
business logic that drift apart:

- `backend_nautilus/backtest/nautilus_cache.py::build_nautilus_cache()` — an in-process
  **facade**, called ONLY by tests today (no production caller).
- `scripts/build_cache_nautilus.py::_build_chunk()` (+ `main()` with `multiprocessing.Pool`)
  — the **real operator-facing** builder, invoked directly and as a subprocess child of
  `scripts/build_cache_range_driver.py`.

Both reimplement date enumeration, chunk/warmup-injection math, the warmup-day report
exclusion gate, an honest-accounting report dataclass, the CacheKey construction, and the
per-day engine replay loop. The canonical key/storage layer (`cache.py`:
`CacheKey`/`CacheStorage`/`CacheContext`) is ALREADY shared — that part is fine and is the
model for what "shared core" should look like. Everything *around* it is duplicated.

This duplication is the **root cause of three judgment-day rounds**: each fix
("fixed in one but not the other") had to be applied twice by hand, and the divergence
recurred. Concretely, the exploration confirmed these live drifts:

1. **R3 chunk/warmup bug** — fixed in the CLI by manually mirroring the facade's `i > 0`
   warmup guard (comment literally says "mirrors nautilus_cache.py").
2. **R4 warmup-day report-exclusion bug** — same bug class fixed twice, in two `is_warmup_day`
   gates with different signatures.
3. **Report field-name drift** — `days_skipped_missing_parquet` (facade) vs
   `days_skipped_missing_data` (CLI) for the same counter.
4. **CacheKey construction drift** — facade omits `engine_order_hash` and relies on the
   dataclass `default_factory`; CLI passes it explicitly. This is exactly the shape of bug
   the re-judge round flagged.
5. **NEW fidelity bug found during exploration — `engine.clear_data()` try-vs-finally
   divergence.** The facade calls `engine.clear_data()` in a `finally` block (always runs);
   the CLI calls it inside `try` (line 379) — so **if `engine.run()` raises mid-chunk, the
   CLI skips `clear_data()` and stale engine data can leak into the NEXT day of the same
   chunk.** This is a real determinism/fidelity risk, currently unexercised by any test.
   Under the project's INVIOLABLE backtest↔live fidelity rule, this must be corrected — but
   only after capturing current behavior in a regression test first.

## Why now

NautilusTrader itself is TRUSTED and intact — this is purely OUR wrapper/orchestration
code. The two-implementation pattern is an active bug factory: every cache-pipeline fix
costs double work and silently regresses. We just discovered a genuine fidelity bug
(#5) hiding in the duplication. Consolidating to ONE source of truth stops the recurring
class of bug at the root and is the cheapest moment to fix the `clear_data()` leak.

## Goals

- **ONE source of truth** for the shared cache-build business logic: chunk/warmup math,
  warmup-day report-exclusion gate, the honest-accounting report shape, the CacheKey
  construction, and the per-day engine replay loop.
- Make both `build_nautilus_cache()` (facade) and `_build_chunk()` (CLI) **thin adapters**
  over that shared core, so a fix in the core fixes both callers by construction.
- **Correct the `engine.clear_data()` fidelity bug** (standardize on `finally`), with
  current behavior captured in a regression test first.
- Eliminate the CacheKey `default_factory` reliance by giving production paths an explicit
  factory that always passes `engine_order_hash`.
- Preserve **bit-exact determinism** — that is the acceptance test for the whole change.

## Non-goals (hard constraints)

- **Behavior-preserving.** Do NOT change cached VALUES or determinism. The ONLY intentional
  behavior change is PR3's `clear_data()` fix, which CORRECTS a divergence (captured in a
  test first).
- **Do NOT touch the NautilusTrader engine** or the legacy `backend/` engine.
- **Actor-build-path unification is OUT of scope.** Both cache builders already use
  `build_raw_actors_and_strategy()` — they do NOT diverge today.
  `build_registry_and_actors()` is a separate live-trading path
  (`scripts/run_live_nautilus.py`); converging it is a riskier, later, separate effort.
- **Preserve CLI multiprocessing/parallel-workers performance.** Any shared-core function
  called from a spawned Windows worker (`_build_chunk_worker`) MUST stay module-level and
  picklable — no closures, no bound instance methods on non-picklable objects, no circular
  import with `scripts.build_cache_nautilus`.
- Do NOT change the CLI's external argv contract or exit codes
  (`build_cache_range_driver.py` consumes it as a black box).
- Do NOT touch `snapshot_copy`, SCREENING, ADR-0008, or the pickle format.

## Approach

**Extract a shared CORE module** (approach (a) from exploration), e.g.
`backend_nautilus/backtest/cache_build_core.py`, housing the duplicated logic. Both
builders become thin adapters: the facade does a sequential loop + direct call; the CLI
layers `argparse` + `multiprocessing` dispatch around the same core. This matches the
precedent already set by `cache.py`. Per-day replay becomes a single implementation, so
the engine call sequence is byte-identical across both — which is what guarantees
bit-exact determinism is preserved.

Rejected alternatives: (b) CLI delegating to the facade per-chunk requires inverting
today's "CLI is the more battle-tested file" reality and restructuring the facade's
whole-range loop into a chunk-callable API — most of (a)'s work with worse separation.
(c) full rewrite is highest-risk and breaks the load-bearing 3-tuple back-compat contract
relied on by 5+ test files, with no incremental rollback point.

## Slice plan (ranked safest-first)

### PR1 — Extract pure date/chunk/warmup math (zero engine risk)
Move date enumeration + chunk/warmup-injection math + the `is_warmup_day` gate into the
shared module. Both `nautilus_cache.py` and `build_cache_nautilus.py::_chunk_days()` call
it. Keep `_chunk_days` as a thin re-export so `test_chunk_warmup_boundary.py` passes
unchanged. **Acceptance:** existing fast unit tests pass unchanged. Pure arithmetic — no
determinism risk. (Could swap order with PR4 — both are the safest.)

### PR2 — Unify the report dataclass
Adopt the spec-mandated field names (`days_skipped_missing_parquet`, `days_attempted`,
etc.) on BOTH `CacheBuildReport` and `BuildChunkResult`, ideally via one shared base
dataclass/mixin. Keep the two types (chunk-scoped vs whole-range is a real semantic
difference) but make field names identical. Preserve the positional 3-tuple unpacking
contract that tests rely on. **Acceptance:** report tests assert identical field names;
diff is additive. Out-of-repo string-parsing blast radius is unverifiable, but NO in-repo
consumer was found.

### PR3 — Extract per-day replay loop + FIX `engine.clear_data()` (highest risk)
Move the per-day replay loop body (`engine.add_data` → `sort_data` → `snapper.clear` →
`engine.run` → `clear_data`) into the shared core, standardizing on the `finally`-based
`clear_data()` (the safer facade behavior) so stale data cannot leak into the next day
after a mid-chunk exception. **First add a regression test capturing current CLI behavior**
(mid-chunk exception followed by continued replay), then apply the fix.
**Acceptance (chain-close only):** the determinism gate
(`test_backtest_determinism.py` + `test_determinism_nautilus_fill.py`, ~22min) green
before/after, PLUS the e2e cache-vs-fresh parity test (`test_cache_parity.py`, ~1h) as the
bit-exact closing proof. A snapshot-diff regression (same date range, byte-identical cache
artifacts pre/post) is recommended before merging.

### PR4 — Explicit CacheKey factory in `cache.py`
Add a `CacheKey.from_context(context, date=...)` (or equivalent) factory so BOTH builders
always pass `engine_order_hash` explicitly, removing production reliance on the
`default_factory`. Do NOT change the existing `field(default_factory=_engine_order_hash)`
default (tests may still use it) — only add the explicit constructor alongside. Smallest,
lowest-risk; touches only `cache.py` + two call sites. Could go first.

## Test / acceptance strategy

- **PR1, PR2, PR4:** fast unit tests only (consistent with the repo's "Fast tier"
  convention in `test_chunk_warmup_boundary.py`). Effectively zero fidelity risk.
- **PR3:** new regression test capturing current `clear_data()` behavior BEFORE the fix;
  the slow determinism gate + e2e cache-vs-fresh parity reserved for **chain close** as the
  bit-exact proof — NOT run per-commit.
- Whole-change acceptance: bit-exact determinism preserved; cache artifacts byte-identical
  for the same date range pre/post (except PR3's corrected exception path).

## Rollback / risk notes

- **PR3 is the only behavior change.** Roll back independently if the determinism or parity
  gate fails. The `clear_data()` fix is the load-bearing risk — gate it hard.
- **Multiprocessing pickling constraint:** any moved core function called from a spawned
  Windows worker must be module-level and picklable; verify the new shared module imports
  cleanly standalone with no circular import against `scripts.build_cache_nautilus`. This
  constrains where exactly the shared core lives.
- **PR2 rename** could break out-of-repo dashboards/notebooks parsing cache-build output by
  field name — unverifiable from code; no in-repo consumer found. Provide a back-compat
  alias if any external dependency surfaces.
- **PR4** touches `cache.py` (widely imported); keep it strictly additive (no change to the
  existing default) to avoid blast radius beyond the two builder call sites.
- **Low-risk consolidation note:** because `build_nautilus_cache()` is **test-only** (no
  production caller), it can become a thin adapter over the shared core with low risk — the
  production-facing CLI is the path that must stay byte-identical.

## Open questions / for user review

- PR2: confirm there is no operator notebook/dashboard outside version control that parses
  cache-build report field names by string (in-repo grep found none). If unsure, ship the
  back-compat alias.
- PR3: confirm the determinism gate (~22min) + e2e parity (~1h) running at chain close
  (not per-commit) is acceptable for the delivery cadence.
