# Proposal — nautilus-depth-backtest-feed-and-hardening

## Status
Draft — planning only (no implementation code in this artifact).

## Origin
Multi-agent Judgment Day on the already-merged Módulo 3.2 (Depth) Nautilus migration.
Every finding referenced below was empirically confirmed in code (file:line) by the orchestrator.
This proposal does not re-litigate them; it plans the fixes.

## Intent

### Problem
The Depth (Módulo 3.2) actors were ported to Nautilus and are selected by the actor
planner, but they are **never fed depth data in the production backtest**. The feeder
`add_depth_data_to_engine()` (`backend_nautilus/backtest/engine_runner.py:1079`) has
**zero production callers** — only `test_engine_runner_depth_wireup.py` invokes it. The
two per-day run loops in `scripts/run_backtest_nautilus.py` (catalog loop ~1612-1644,
non-catalog loop ~1648-1693) add ticks/quotes/bars, `sort_data()`, `run()`, but never
add `BucketedDepthSnapshot`. Result: any strategy using a depth key silently backtests
against a book that was never populated — a **fidelity violation** (the "edge" is
measured against absent data). No E2E test catches this.

Secondary problems (confirmed) span promotion honesty, the raw-L2 recorder used to
accumulate the future book source, the recorder's API/supervisor recovery surface, and
depth test teeth. These are lower-severity but compound risk around the same subsystem.

### Why now
- The migration is already merged and reported as `LISTO`/screening in the tiers matrix,
  so a strategy author can pick a depth key today and get silently-wrong results.
- Fidelity is the project's inviolable invariant (CLAUDE.md CORE). A backtest feeding no
  depth data is exactly the class of "silent fidelity drift" the project forbids.
- The raw-L2 recorder is the accumulation path for the future book-aware work (P1.3);
  its dedup/lock/backpressure bugs corrupt the data we will depend on later, so they are
  cheapest to fix before more data accumulates.

### Success
- A depth-key strategy backtest actually receives `BucketedDepthSnapshot` and publishes a
  non-None depth registry key, proven by an E2E test that fails on current master.
- Non-depth backtests are **byte-identical** to today (no feed, no behavior change).
- Promotion tooling can no longer read a plain `VALIDATED` for a screening-only depth
  strategy — screening tier is surfaced and gates honor it.
- The raw-L2 recorder no longer silently drops same-ms diffs, leaks its writer lock on
  flush failure, or lets a tap exception kill the WS depth handler.
- Depth parity tests gain real mutation teeth (Z_SIG, ad-hoc primitives, runtime
  wall-clock gate).

## Scope

### In scope
- **PR1 (CRITICAL):** wire the depth feeder into both production run loops, gated on the
  presence of a depth actor in the plan; delta spec + E2E integration test.
- **PR2:** trust-tier-aware promotion status so screening-only depth plans are not
  promotable as `VALIDATED`.
- **PR3:** `backend/recorder/depth_l2_raw_recorder.py` + `backend/main.py` hardening
  (dedup, writer-marker leak, tap guard, buffer bounds, checkpoint cost, flush-timestamp).
- **PR4:** `backend/api/routes.py` + `scripts/supervisor.py` recovery surface (retriable
  stop, writer-lock-busy vs already-running, status gating, stale-marker CLI escape hatch,
  restart threshold tuning).
- **PR5:** depth test teeth (stacking Z_SIG mutation, ad-hoc primitives, tolerance,
  runtime wall-clock gate, fixture-density guard).

### Out of scope (explicitly DEFERRED — do NOT plan or touch)
- Cribado/cache rebuild (`build_cache_nautilus.py` rerun) — user will bundle with separate
  indicator work.
- P1.3 `nautilus_l2_fill` / book-aware fills.
- Real-trading operativa.
- Raw-L2 detectors (spoofing / pay_movement / layering / etc.).
- Porting any new depth key or changing the bucketed-DOM data contract. Data source stays
  the $100-bucketed DOM (`data/btcusdt/depth_snapshots/*.parquet`); keys needing a raw book
  stay `None` + warning.

## Approach and rationale

### PR1 — feed depth into the backtest (fidelity-critical)
The feeder already exists and is correct (`load_depth()` returns ts-sorted snapshots;
`engine.add_data(depths, sort=False)` interleaves via `sort_data()`). The only missing
piece is the **call site**. Both run loops already have `plan` in scope (built ~1202) and
`plan.actor_trust_tiers` already enumerates exactly the four depth actors
(`DepthSnapshotActor`, `WallActor`, `StackingActor`, `ExhaustionActor`). That property is
the clean predicate: **feed depth iff `plan.actor_trust_tiers` is non-empty** (only depth
actors get a tier). Rationale for reusing it over a hardcoded set: single source of truth —
if a new depth actor is added to the tier map, the feed predicate follows automatically.

Call the feeder **per day**, before `engine.sort_data()`, in both loops, matching the
existing per-day batching (the feeder loads only that day's range). When no depth actor is
present the predicate is false, the feeder is never called, and the run is byte-identical —
this is the guardrail the delta spec asserts.

Rationale for a delta spec on PR1 only: it is the fidelity-critical slice with a real
behavioral contract (feed-iff-present, byte-identical-otherwise, real key published). The
hardening PRs are bug-fixes against confirmed defects and are adequately specified by a
task checklist.

### PR2 — promotion honesty
`ActorPlan.validation_status` returns `VALIDATED` whenever `unsupported` is empty, ignoring
`actor_trust_tiers`. A promotion gate reading `validation_status` alone could promote a
screening-only depth strategy — violating "finalistas SIEMPRE Replay Nautilus, never
promote screening." Surface a trust-aware, non-promotable status (e.g. `validation_status`
reflects `SCREENING`, or an explicit `is_promotable` field) whenever any planned actor is
SCREENING tier. Keep coverage% reporting intact; update CLI/report consumers + gates/tests.

### PR3 — raw-L2 recorder hardening
Append-safe dedup by `(timestamp, U, u, pu)` (not timestamp-only), writer-marker release
on the flush-failure path without losing the failure signal, a try/except tap guard in
`main.py` (only if no outer guard already exists — verify first), bounded buffers with a
drop/self-disable backpressure policy, honest checkpoint-cost contract, and a
flush-timestamp updated only after successful task scheduling.

### PR4 — API + supervisor recovery
Distinguish retriable stop failures from already-stopped; differentiate writer-lock-busy
from already-running on start; gate supervisor success on body status not HTTP 200; add a
CLI to clear a stale writer marker and surface lock-occupied in status; allow the L2
restart threshold to be tuned independently.

### PR5 — test teeth
Add a stacking Z_SIG mutation test; reimplement the shared primitives ad-hoc (or add a
primitive-level mutation test) so a bug in `_bucket`/`_build_population`/`BucketDeltaTracker`
is visible; tighten (or justify) the 2× legacy tolerance; add a runtime monkeypatch
wall-clock gate for the four depth actors; guard the time-eviction test with a
fixture-density precondition.

## Delivery — 5 CHAINED PRs (stacked-to-main)

| PR | Title | Primary files | Spec |
|----|-------|---------------|------|
| PR1 | Feed depth into the backtest + E2E test | `scripts/run_backtest_nautilus.py`, `backend_nautilus/tests/test_backtest_depth_feed_e2e.py` (new) | delta spec (this change) |
| PR2 | Promotion honesty (trust-tier-aware status) | `backend_nautilus/backtest/actor_planner.py`, CLI/report consumers, tests | checklist |
| PR3 | L2 raw recorder hardening | `backend/recorder/depth_l2_raw_recorder.py`, `backend/main.py`, tests | checklist |
| PR4 | API + supervisor recovery | `backend/api/routes.py`, `scripts/supervisor.py`, tests | checklist |
| PR5 | Depth test teeth | `backend_nautilus/tests/test_stacking_parity.py`, new wall-clock/fixture guards | checklist |

Chain strategy: **stacked-to-main**. Each PR targets `master` in order; each lands
independently. Dependency diagram (📍 marks the PR under review, filled in per PR body):

```
master ──> PR1 ──> PR2 ──> PR3 ──> PR4 ──> PR5
        (feed)  (promo) (recorder)(api/sup)(tests)
```

PR1 must land first: it is the fidelity fix and the E2E test guards the whole subsystem.
PR2 depends on nothing in PR1 mechanically but is sequenced after so the honest-promotion
status lands on top of a subsystem that actually produces data. PR3/PR4/PR5 are
independent bug-fix slices ordered by blast radius (recorder data integrity → recovery
surface → test teeth).

## Review Workload Forecast

- **Estimated changed lines (all 5 PRs):** ~700-1000 (well over 400).
- **Per-PR budget:** each slice targeted ≤400 changed lines / ≤60 min review.
  - PR1 ~120-180 (two call sites + one E2E test).
  - PR2 ~120-200 (status property + consumers + tests).
  - PR3 ~200-320 (six recorder fixes + regression tests) — highest; may itself split if it
    breaches 400 at apply time.
  - PR4 ~150-250 (five API/supervisor fixes + tests).
  - PR5 ~150-250 (mutation tests + guards).
- **Touches hot paths?** No auth/payments/security/update. But PR1 touches a
  **fidelity-critical** backtest path and PR3 touches a WS live-data handler — both warrant
  a fresh-context review before PR.
- **400-line budget risk:** High.
- **Chained PRs recommended:** **Yes.**
- **Decision needed before apply:** confirm stacked-to-main and per-PR size discipline;
  flag PR3 as the split-risk slice.
