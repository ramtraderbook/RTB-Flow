# Proposal: nautilus-screening-speed-benchmarks (SDD-2)

> Phase: propose · Project: rtb-flow-v1.0 · Store: hybrid
> Engram: `sdd/nautilus-screening-speed-benchmarks/proposal`
> Date: 2026-06-08 · Builds on: SDD-1 (native execution trustworthy, archived) · Reads: explore obs #1437
> Master plan: `nautilus/professional-backtester-plan` (obs #1421) — correctness → speed → same-path live

---

## 1. Intent

### Problem
The Nautilus-native cache contract (WU 3.1–3.4) is DONE and trustworthy: strict 5-field `CacheKey`,
byte-reproducible DayCaches with stale rejection, chunked builder, and a cache-vs-fresh parity gate.
But the only consumer today is `evaluate_from_nautilus_cache()` — **single-strategy**. Screening N YAML
strategies means N separate calls, and each call **re-reads the same `pkl.gz` DayCaches from disk**.
The cache pays for tick-replay avoidance but throws away its biggest lever: the in-memory snapshots are
loaded once and could be shared across every strategy in a screening sweep.

### Why now
SDD-1 proved the native path is faithful (structural trade parity, 4 fidelity gates, bit-exact determinism).
With correctness locked, the master plan's next phase is **speed at screening scale** on that now-trustworthy
path. Edge-hunting over hundreds of YAML candidates is the core product workflow (profitable bots = Priority 1).
Without batch sharing, a 100-strategy × multi-month sweep re-reads each DayCache 100×, which does not scale.

### Success looks like
- One in-memory load of the DayCache range feeds **N isolated strategies** in a single process.
- Per-strategy SCREENING metrics are **byte-identical** to running the single-strategy evaluator N times
  (batch == sequential — no cross-strategy contamination, no fidelity loss).
- A **reproducible benchmark harness** reports wall-time and speedup-vs-fresh-replay, so the doc's
  "Screening Benchmark Playbook" can finally carry **measured** SLAs instead of TODO placeholders.
- The inviolable rule survives intact: **cache = SCREENING, finalists = fresh Nautilus replay**.

---

## 2. Scope

### In scope (two work units)

**WU 3.5 — mass-batch evaluator** (core speed lever)
- New `batch_evaluate_from_nautilus_cache(strategy_names, date_from, date_to, ...)` in
  `backend_nautilus/backtest/nautilus_cache_evaluator.py` (Approach A: augment existing module, mirror Capa 3).
- Loads `CacheStorage.load_range_strict(keys)` **ONCE** for the range.
- Builds N **isolated** `(RegistryAdapter, RegistryBridge, YAMLSignalStrategy, TradeSimulator)` tuples upfront.
- Iterates each in-memory snapshot once; feeds `registry.set(k, v)` into **each** strategy's own registry,
  calls each `strategy._evaluate(ts_ms)` and `_check_exit_at_price()`, preserving per-strategy `reset_daily()`
  at day boundaries.
- Returns per-strategy `BacktestMetrics`, each annotated `result_class="SCREENING"`, `cache_source="nautilus_native"`.
- CLI surface: `--strategy-list` flag on `scripts/run_backtest_nautilus.py` OR a new `scripts/run_batch_nautilus.py`
  (decision deferred to design; new script preferred to avoid bloating the single-strategy CLI).

**WU 3.7 — reproducible benchmark harness**
- New `scripts/benchmark_nautilus_cache.py` measuring wall-time across the matrix:
  `1 strat × 1d`, `1 strat × 30d`, `10 strats × 30d`, `100 strats × range`, plus **speedup vs fresh replay**.
- Produces a reproducible report (machine metadata + per-scenario wall-time + speedup ratios).
- Stable targets land in `docs/NAUTILUS_BACKTESTER_USAGE.md` **only AFTER first real measurements** — never invented.

### Out of scope (explicit non-goals)
- **NOT WU 3.6 Generator integration** — separate PR. Must NOT touch the DEPRECATED `backend/generator/engine.py`.
  Prefer a standalone batch runner so legacy Generator UI workflows stay untouched.
- **NOT changing the result class** — cache output is ALWAYS `SCREENING`. Finalists ALWAYS go through fresh
  Nautilus replay (inviolable). This PR cannot emit `VALIDATED` from cache.
- **NOT multi-symbol or full-depth** — current cache is BTCUSDT precise-only; that limitation is preserved.
- **NOT changing the cache contract** — WU 3.1–3.4 (`cache.py`, builder, parity gates, cache-mode API/UI) are DONE
  and correct. No `CacheKey`, hashing, or storage changes.
- **NOT promoting `nautilus_trade_fill` to default execution mode** — that is SDD-3 territory. Default stays
  `compat_fixed_slippage`. Batch screening runs on the existing cache execution mode.
- **NOT retiring `nautilus_cache.py` compat shim** (WU 3.8) — follow-up, not this change.

---

## 3. Approach (with rationale)

### Chosen: Approach A — augment `nautilus_cache_evaluator.py`
Add one `batch_evaluate_from_nautilus_cache()` alongside the existing single-strategy function. It reuses the
proven cache contract, mirrors the legacy Capa 3 "load day once, evaluate strategies" pattern, keeps the surface
area minimal (one function + one CLI + tests), and shares all `result_class`/`cache_source` annotation logic.

Rejected:
- **Approach B (separate `NautilusBatchEvaluator` class)** — cleaner extension story but more boilerplate and a
  larger PR for no first-slice benefit. Revisit if async progress/early-stop becomes a requirement.
- **Approach C (multiprocessing.Pool over single-strategy evaluator)** — trivial isolation but defeats the whole
  point: N× pkl re-reads, Windows `spawn` overhead, no snapshot sharing. Wrong tool for the speed goal.

### CRITICAL design gate — measure isolation cost BEFORE building the full evaluator
The explore flagged registry-isolation cost at scale as a **RISK that must be measured, not assumed**:
N strategies × ~750 keys × ~288 snapshots/day ⇒ **~21.6M `dict.set()`/day at N=100**. The pure-Python
per-snapshot × per-strategy feed loop may or may not be viable at that scale.

**Therefore the FIRST acceptance gate is an isolation micro-benchmark, not the full evaluator.** Before the
multi-day batch evaluator is accepted, we must prove the per-snapshot feed loop is viable for **N=10 and N=100
over 1 day** against an explicit, recorded wall-time bar. Proposed viability bar (to be CONFIRMED with the first
measurement, not invented now):

> **Viability bar (provisional): < ~0.5 s/strategy/day amortized at N=100 over 1 day**, i.e. a 100-strategy
> single-day batch completes in roughly the low tens of seconds on the reference machine, and N=10 scales
> sub-linearly relative to 10× the single-strategy baseline.

The exact number is set from the FIRST micro-benchmark run during apply; the proposal commits to the *shape*
of the gate (a recorded measurable bar that must pass before the full evaluator is accepted), not a fabricated
constant.

**Fallback if the pure-Python loop is too slow (OPEN DECISION — do not silently commit):**
- shared read-only snapshot dict with copy-on-write per-strategy overlay, OR
- vectorized / columnar evaluation of the snapshot stream across strategies, OR
- chunked strategy batches (e.g. groups of 25) to bound peak memory and per-snapshot fan-out.

Design (`sdd-design`) must name which fallback is preferred and under what threshold it triggers, so apply does
not blindly build an approach that cannot scale.

### Pre-build confirmations (must resolve before evaluator code)
- **`RegistryAdapter._store` vs `_values`**: `BarSnapshotActor` reads `_store`; `CacheWriter.snapshot()` falls back
  `_values` → `_store` → `get_all()`. Confirm both refer to the SAME dict before the evaluator feeds snapshots,
  so the batch read path matches what the writer captured.
- **`reset_daily()` at day boundaries**: must be called per-strategy per-day and must NOT corrupt open-position
  state across midnight. Verify idempotence and that it does not clear positions that legitimately span the boundary.

---

## 4. Acceptance criteria (verifiable — committed)

1. **Isolation-first gate**: an isolation micro-benchmark passes an explicit, recorded viability bar for
   **N=10 and N=100 over 1 day** (bar stated as a measurable number, confirmed at first measurement) **BEFORE**
   the full multi-day evaluator is accepted.
2. **Batch == sequential parity (correctness gate)**: `batch_evaluate_from_nautilus_cache()` produces, for N
   strategies over a date range, per-strategy SCREENING metrics that are **byte-identical** to calling
   `evaluate_from_nautilus_cache()` once per strategy. No cross-strategy contamination.
3. **Single load**: the batch path loads each DayCache `pkl.gz` **at most ONCE** per range (no N× re-reads),
   verifiable via a read counter or mock.
4. **Benchmark matrix**: the harness runs `1×1d`, `1×30d`, `10×30d`, `100×range` and reports wall-time +
   speedup-vs-fresh-replay, **reproducibly**.
5. **Classification**: all batch results carry `result_class="SCREENING"` and `cache_source="nautilus_native"`.
6. **Determinism**: a batch run executed twice produces **identical** per-strategy metrics.

---

## 5. Hard constraints (restated)

- **Fidelity inviolable**: sim-time only, no wall-clock leaks in any path affecting published values; cache stays
  byte-reproducible with stale rejection via `code_hash` + `actor_plan_hash`; **full canonical actor plan only**
  (the minimal plan diverges in PnL — documented +0.99 vs +4.35 on 1 day).
- **strict_tdd = TRUE**: `backend_nautilus` tests and benchmarks MUST run with
  `C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe` (default python lacks `nautilus_trader`).
- **Screening boundary**: cache = SCREENING; finalists = fresh Nautilus replay. This change cannot weaken that.

---

## 6. Risks / open questions

| # | Risk | Mitigation / status |
|---|---|---|
| 1 | Registry isolation cost at large N (~21.6M dict.set()/day at N=100) | **Isolation-first acceptance gate** (criterion 1); named fallbacks if the loop is too slow |
| 2 | `RegistryAdapter._store` vs `_values` attribute ambiguity | Confirm both refer to the same dict BEFORE evaluator build (pre-build confirmation) |
| 3 | `reset_daily()` per-strategy at day boundary corrupting open positions across midnight | Verify idempotence + position-state preservation in tests |
| 4 | Benchmark numbers machine-specific | Report records machine metadata; targets are reference points, not portable SLAs |
| 5 | Windows `multiprocessing.Pool` (`spawn`) instability | First slice stays single-process sequential batch; no Pool |

---

## 7. Delivery / size forecast

- Explore estimate: ~400 lines total (evaluator ~150 + CLI ~80 + tests ~100 + benchmark ~70).
- **Likely SPLITS into two PRs** (delivery_strategy = ask-on-risk):
  - **PR1** — `batch_evaluate_from_nautilus_cache()` + isolation micro-benchmark + batch==sequential/isolation
    tests + CLI surface.
  - **PR2** — `scripts/benchmark_nautilus_cache.py` + recorded benchmark targets in
    `docs/NAUTILUS_BACKTESTER_USAGE.md` (from real measurements).
- 400-line budget is tight; the isolation gate may also pull the fallback approach into scope, reinforcing the split.

---

## 8. Affected files (from explore)

- `backend_nautilus/backtest/nautilus_cache_evaluator.py` — add `batch_evaluate_from_nautilus_cache()`
- `scripts/run_backtest_nautilus.py` (new `--strategy-list`) OR new `scripts/run_batch_nautilus.py`
- `backend_nautilus/tests/test_batch_evaluator.py` (NEW) — isolation + batch==sequential parity + determinism
- `scripts/benchmark_nautilus_cache.py` (NEW) — reproducible benchmark harness
- `docs/NAUTILUS_BACKTESTER_USAGE.md` — stable targets AFTER first measurements
- `backend_nautilus/backtest/cache.py` — NO changes (contract is DONE)

---

## 9. Next recommended
`sdd-spec` and `sdd-design` can run in parallel (both read this proposal).
Design must resolve the isolation-fallback decision and the CLI-surface choice.
