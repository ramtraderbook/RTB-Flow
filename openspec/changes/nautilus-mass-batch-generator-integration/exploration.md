## Exploration: Nautilus Mass Batch / Generator Integration (B3)

### Current State

**B1 (merged)**: `nautilus_trade_fill` is the canonical default. Parity gates hardened. Experimental metadata removed.

**Generator Nautilus dispatch — already working for all three modes:**

| Mode | Dispatch | Batch shape | Status |
|------|----------|-------------|--------|
| Manual (`/run-manual` + `use_nautilus=true`) | Subprocess → `nautilus_batch_worker` | batch-of-1 via `batch_evaluate_from_nautilus_cache` | DONE |
| Auto (`/run` + `use_nautilus=true`) | Subprocess → `nautilus_batch_worker` | **Mass batch** — all N strategies in one subprocess, snapshot-outer loop (ADR-1) | DONE |
| LLM (`/llm/runs` + `use_nautilus=true`) | Per-iteration micro-run → `nautilus_batch_worker` | batch-of-1 per iteration (inherent — feedback loop requires sequential eval) | DONE |

**Nautilus-native cache infrastructure — DONE:**
- `build_cache_nautilus.py` — chunk-based cache builder with warmup, idempotent
- `benchmark_nautilus_cache.py` — reproducible matrix harness (1x1d, 10xNd, MxNd)
- `nautilus_cache_evaluator.py` — single + batch eval with strict cache validation
- Cache key schema: `date + symbol + code_hash + actor_plan_hash + execution_mode`
- Hard-fail on missing/stale/invalid cache (no silent fallback)
- `result_class=SCREENING` inviolable on all cache-backed results

**Frontend — DONE:**
- `ConfigPanel.jsx` has `useNautilus` toggle (line 1468), passed in all three run payloads
- `ResultsTable.jsx` renders SCREENING badge when `result_class === "SCREENING"`
- `NautilusScreening.test.jsx` — 16 Vitest tests covering toggle + badge

### Affected Areas

| Area | Current state | B3 gap |
|------|---------------|--------|
| `backend/api/generator_routes.py` | Auto Nautilus dispatch works (lines 647-744) | No pre-flight cache coverage check before spawning worker |
| `backend_nautilus/generator/nautilus_batch_worker.py` | Mass batch via `batch_evaluate_from_nautilus_cache` | Single-process only; no parallelism for 100+ strategies |
| `backend_nautilus/backtest/nautilus_cache_evaluator.py` | `batch_evaluate_from_nautilus_cache` (snapshot-outer, ADR-1) | No Capa 3 equivalent (multi-process parallel) |
| `scripts/build_cache_nautilus.py` | CLI-only cache builder | No Generator UI integration (CachePanel only builds legacy cache) |
| `frontend/src/components/generator/ConfigPanel.jsx` | Nautilus toggle exists | No Nautilus cache build button or coverage indicator |
| `frontend/src/components/generator/CachePanel.jsx` | Legacy cache build UI only | No Nautilus cache build endpoint wiring |
| `docs/NAUTILUS_COMPLETION_PLAN.md` | "Mass batch PENDING" | Statement is stale — Auto mode IS mass batch already |
| Fresh replay promotion | Manual CLI step | No "promote to VALIDATED" workflow from Generator UI |

### Approaches

#### 1. Pre-flight cache coverage check + UX hardening (SMALLEST SLICE)

Add a cache coverage pre-flight check to the Auto/Manual Nautilus dispatch path in `generator_routes.py`. Before spawning the worker, verify that the Nautilus-native cache covers every day in `[date_from, date_to]`. If not, return HTTP 400 with a clear message listing missing dates and the build command.

- **Pros**: Prevents wasted subprocess spawn + operator confusion when cache is incomplete. ~30 lines. No fidelity risk. Improves operator UX significantly.
- **Cons**: Small — adds one more check before dispatch.
- **Effort**: Low

#### 2. Nautilus cache build from Generator UI

Wire the existing `CachePanel.jsx` (or a new NautilusCachePanel) to trigger `scripts/build_cache_nautilus.py` via a new API endpoint (`POST /api/cache/build-nautilus`). The endpoint spawns the cache builder as a subprocess under `.venv-nautilus` (same pattern as `nautilus_batch_worker`).

- **Pros**: Operators can build Nautilus cache from the same UI they use to run Generator sweeps. Eliminates CLI-only friction.
- **Cons**: New API endpoint, new subprocess management, progress reporting. ~200 lines backend + ~100 lines frontend.
- **Effort**: Medium

#### 3. Parallel batch evaluation (Capa 3 for Nautilus cache)

Add `batch_evaluate_from_nautilus_cache_parallel` that distributes N strategies across M worker processes, each loading its own DayCache subset. Similar to legacy `evaluate_strategies_parallel` (Capa 3).

- **Pros**: 100+ strategies × 30 days would benefit from multi-core. Current single-process batch is ~0.03 s/strat/day (benchmark); parallel could push to ~0.01 s/strat/day.
- **Cons**: Complex — DayCache is large (3-7 MB/day), IPC overhead for strategy results. The snapshot-outer loop (ADR-1) already amortizes decode; parallelism only helps when N is very large. Windows `spawn` overhead.
- **Effort**: High

#### 4. Fresh replay promotion workflow

Add a "Promote to VALIDATED" action in the Generator UI that takes a SCREENING finalist strategy and runs fresh Nautilus replay (no cache flags) via the existing `/api/nautilus/backtest/run` endpoint. The result replaces the SCREENING row with a VALIDATED row.

- **Pros**: Closes the screening-to-validation loop within the Generator workflow. Operators don't need to leave the UI.
- **Cons**: Cross-panel integration (Generator results → Nautilus backtest). Result merging logic. ~150 lines.
- **Effort**: Medium

### Recommendation

**Approach 1 (pre-flight cache check) is the smallest B3 slice that moves the system forward without breaking fidelity.**

Rationale:
- The "mass batch" infrastructure is ALREADY DONE — Auto mode dispatches all N strategies to `nautilus_batch_worker` in a single subprocess, which calls `batch_evaluate_from_nautilus_cache` with snapshot-outer loop amortization. The NAUTILUS_COMPLETION_PLAN statement "Mass batch PENDING" is stale.
- The real gap is **operator UX**: when cache is incomplete, the worker hard-fails with `NAUTILUS_CACHE_MISSING` after the subprocess has already started. A pre-flight check catches this before spawn and returns a clear HTTP 400 with actionable guidance.
- This is ~30 lines of code, zero fidelity risk, and immediately improves the operator experience.

**For a fuller B3 scope**, combine Approach 1 + Approach 2 (Nautilus cache build from Generator UI). This gives operators the complete loop: build cache → run mass batch → see SCREENING results — all from the Generator page.

### Risks

| Risk | Likelihood | Impact | Mitigation |
|------|------------|--------|------------|
| Pre-flight check adds latency to dispatch | Low | Negligible — cache directory listing is O(days) | Only check when `use_nautilus=true` |
| Nautilus cache build from UI blocks other Generator operations | Medium | Medium — subprocess occupies `_current_process` slot | Use a separate process tracker for cache builds |
| Parallel batch eval breaks ADR-2 isolation contract | Medium | High — cross-contamination of strategy contexts | Each process gets its own DayCache load; no shared state |
| Stale NAUTILUS_COMPLETION_PLAN misleads future work | High | Low — documentation debt | Update plan to reflect Auto mode mass batch is DONE |
| LLM mode cannot be mass-batched | N/A | N/A — inherent design constraint | Document clearly; per-iteration micro-run is correct for feedback loop |

### PR Slicing Recommendation

| PR | Scope | Lines | Risk |
|----|-------|-------|------|
| PR1 | Pre-flight cache coverage check (Approach 1) + update NAUTILUS_COMPLETION_PLAN | ~50 | Low |
| PR2 | Nautilus cache build endpoint + Generator UI integration (Approach 2) | ~300 | Medium |
| PR3 (optional) | Fresh replay promotion workflow (Approach 4) | ~150 | Medium |
| PR4 (defer) | Parallel batch eval (Approach 3) | ~400 | High — defer until 100+ strategy sweeps are needed |

**Recommended B3 = PR1 only** (smallest forward-moving slice). PR2-PR4 are independent follow-ups.

### Ready for Proposal

**Yes.** The orchestrator should tell the user:

> "Good news: the mass batch infrastructure is already done — Auto mode with `use_nautilus=true` dispatches all strategies to `nautilus_batch_worker` in a single subprocess with snapshot-outer loop amortization. The COMPLETION_PLAN statement is stale.
>
> The real B3 gap is operator UX: pre-flight cache coverage checks, Nautilus cache build from the Generator UI, and a fresh replay promotion workflow. The smallest slice is PR1 (~50 lines): add a cache coverage pre-flight check to the Auto/Manual Nautilus dispatch, and update the COMPLETION_PLAN to reflect reality.
>
> Want to proceed with PR1, or scope B3 wider to include the cache build UI?"
