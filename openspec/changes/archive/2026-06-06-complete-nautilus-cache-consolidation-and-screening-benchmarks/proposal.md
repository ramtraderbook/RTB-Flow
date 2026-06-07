# Proposal: Complete Nautilus Cache Consolidation and Screening Benchmarks

**Change ID:** `complete-nautilus-cache-consolidation-and-screening-benchmarks`
**Date:** 2026-06-05
**Mode:** SDD interactive, OpenSpec + Engram requested
**Slice:** A — Backend/CLI Nautilus cache contract only
**Owner:** RTB-Flow v1.0 / Nautilus canonical backend

---

## 1. Intent

Consolidate the active Nautilus-native indicator cache contract so cache-mode screening runs are explicit, deterministic, fail-safe, and physically separated from the legacy indicator cache.

This proposal intentionally targets the first reviewable implementation slice after the Nautilus foundation work:

- align the documented Nautilus cache builder with the CLI cache evaluator;
- make stale or missing cache data a hard failure for cache-mode runs;
- keep cache results classified as `SCREENING` only;
- preserve fresh Nautilus replay as the required final validation path before claiming strategy edge.

---

## 2. Problem statement and current-state truth

Exploration found three overlapping cache surfaces:

1. **Canonical-by-spec cache:** `backend_nautilus/backtest/cache.py`, keyed by `date + symbol + code_hash + actor_plan_hash + execution_mode`, with stale rejection semantics.
2. **Actually used Nautilus-native evaluator path:** `backend_nautilus/backtest/nautilus_cache.py` and `nautilus_cache_evaluator.py`, using simple `YYYY-MM-DD.pkl.gz` files and weak code-hash warning behavior.
3. **Legacy bridge path:** `backend_nautilus/backtest/legacy_cache_bridge.py`, reading legacy `backend/` indicator cache files from `data/indicator_cache/{symbol}_{mode}/`.

The most important current-state bug/risk is that `scripts/build_cache_nautilus.py` writes through the strict `CacheStorage` path by default to `data/indicator_cache/btcusdt_precise`, while `scripts/run_backtest_nautilus.py --use-nautilus-cache` reads through `NautilusCacheStorage` from `data/nautilus_indicator_cache/btcusdt_precise`. As written, the documented Nautilus cache build command does not obviously feed the documented Nautilus-native cache evaluation command.

Additional risks:

- Nautilus-native cache can be stale, partial, or wrong-plan without a hard failure in the active path.
- Missing cache days may be skipped, producing screening metrics over a smaller range than requested.
- `data/indicator_cache/btcusdt_precise` is ambiguous because it also hosts legacy cache data with a different schema.
- The active builder/evaluator mismatch makes benchmark numbers hard to trust.
- Operators may mistake cache screening output for validation-grade edge proof.

---

## 3. Proposal question round

Interactive proposal mode normally pauses here for user questions before finalizing. This delegated phase included approved product/design decisions, so the proposal proceeds with those as binding assumptions. The following questions remain useful for parent/user review before later slices:

1. Should a future explicit fallback flag exist for mixed cache/fresh replay, or should Nautilus cache-mode remain hard-fail only indefinitely?
2. Should benchmark reporting become a dedicated script, or is a documented command matrix enough for the first benchmark slice?
3. Should the API/UI expose both legacy and Nautilus cache modes at once, or should legacy cache be hidden behind an advanced/deprecated control?
4. When Nautilus-native batch screening arrives, should it reuse this single-strategy cache evaluator or introduce a separate multi-strategy evaluator contract?

Current proposal assumptions:

- Cache miss/stale hard-fails for `--use-nautilus-cache` runs.
- No mixed fallback is introduced in Slice A.
- Nautilus-native cache defaults to `data/nautilus_indicator_cache/btcusdt_precise`.
- API/UI/docs polish and full benchmark playbook are follow-up slices unless implementation remains safely under the review budget.

---

## 4. Scope for Slice A

### In scope

#### 4.1 Canonical Nautilus-native cache contract

- Make `backend_nautilus/backtest/cache.py` the active storage/key policy for Nautilus-native cache runs, or wrap the current compatibility module so the active CLI path enforces the same contract.
- Use a physically separate Nautilus cache directory by default:
  - `data/nautilus_indicator_cache/btcusdt_precise`
- Require cache keys/metadata to validate:
  - date;
  - symbol;
  - code hash;
  - actor plan hash;
  - execution mode.

#### 4.2 Builder/evaluator alignment

- Ensure `scripts/build_cache_nautilus.py` builds the same format/path that `scripts/run_backtest_nautilus.py --use-nautilus-cache` reads.
- Ensure cached snapshots represent strategy evaluation boundaries, not only a final end-of-day registry snapshot.
- Add `--cache-dir` support only where needed for tests/operator clarity.

#### 4.3 Hard-fail behavior for cache-mode runs

- Stale cache MUST fail the run with a clear error.
- Missing requested days MUST fail the run with a clear error.
- Partial/mixed provenance MUST NOT silently produce metrics.
- No fallback to fresh replay is introduced in this slice.

#### 4.4 Result metadata

Cache-derived metrics must include enough metadata for auditability:

- `result_class=SCREENING`;
- `cache_source=nautilus_native`;
- cache directory/source;
- requested date coverage;
- cache key components or hashes;
- stale/missing status when rejected.

#### 4.5 Legacy bridge preservation

- Keep `--use-indicator-cache` as a compatibility path for the legacy bridge.
- Keep `legacy_indicator_bridge` distinct from `nautilus_native` in result metadata.
- Do not migrate Generator/legacy cache behavior in Slice A.

#### 4.6 Tests

Add fast/default-suite coverage for:

- documented builder output can be consumed by `--use-nautilus-cache` evaluator;
- stale key components are rejected in the active path;
- missing cache days hard-fail instead of skipping;
- cache results remain `SCREENING`;
- cache-mode output is deterministic for identical cache/config inputs;
- legacy bridge metadata remains distinct.

Heavy multi-day parity gates may remain manual/on-demand.

---

## 5. Out of scope for Slice A

- API/UI mode selector changes (`none | legacy_indicator_bridge | nautilus_native`).
- Frontend labels, warnings, badges, or build flow.
- Full docs polish and benchmark playbook updates.
- Generator/legacy cache Capa 2/3 migration to Nautilus-native.
- Multi-strategy Nautilus-native batch evaluation.
- Indicator math changes.
- Strategy YAML logic changes.
- Fill model, order model, paper/live, L2/depth, Binance execution, or real trading changes.
- Making cache results `VALIDATED`.
- Adding implicit cache miss fallback.
- Modifying `backend/` legacy code unless a narrow compatibility reason is explicitly justified later.

---

## 6. Affected areas

| Area | Expected impact |
|---|---|
| `backend_nautilus/backtest/cache.py` | Canonical key/storage/read policy for active Nautilus-native cache |
| `backend_nautilus/backtest/nautilus_cache.py` | Deprecated wrapper or compatibility adapter, not divergent policy |
| `backend_nautilus/backtest/nautilus_cache_evaluator.py` | Enforce strict reads, hard-fail misses/stale data, emit screening metadata |
| `backend_nautilus/backtest/bar_snapshot_actor.py` | Ensure snapshots are captured at evaluation boundaries if needed |
| `scripts/build_cache_nautilus.py` | Build the same cache format/path that CLI cache eval reads |
| `scripts/run_backtest_nautilus.py` | Wire `--use-nautilus-cache` to strict active contract and metadata |
| `backend_nautilus/tests/*cache*`, `test_run_backtest_nautilus.py` | Add/adjust cache contract tests |

Legacy `backend/` should not be changed. Existing legacy cache files remain compatibility inputs only for `legacy_indicator_bridge`.

---

## 7. Impact on LEGACY vs CANONICAL

### CANONICAL — `backend_nautilus/`

This change is canonical-backend work. It clarifies Nautilus-native cache as screening infrastructure for the Nautilus backtester and aligns the active CLI path with OpenSpec intent.

### LEGACY — `backend/`

No direct legacy backend changes are planned. The legacy indicator cache remains useful for Generator-era workflows and the existing bridge, but it is not promoted as Nautilus execution truth.

### Storage paths

- Nautilus-native cache default: `data/nautilus_indicator_cache/btcusdt_precise`.
- Legacy cache default remains: `data/indicator_cache/btcusdt_precise`.

The physical separation is intentional to avoid schema collision and operator confusion.

---

## 8. Fidelity impact

This change is fidelity-positive and must not alter trading decisions.

### Determinism

- Cache reads must be deterministic for the same cache files, strategy, config, actor plan, and execution mode.
- Missing/stale data must reject the run instead of producing smaller-range or mixed-provenance metrics.

### Parity

- Cache remains a screening accelerator, not execution truth.
- Parity tests should compare cached registry snapshots to fresh replay within existing tolerance expectations where practical.
- Heavy 3-day parity remains manual/on-demand if too slow for the default suite.

### Wall-clock

- Wall-clock may be used only for telemetry/benchmark timing.
- Wall-clock must not affect indicator values, signal generation, throttling, cache keys, order decisions, fills, or reported trading metrics.

### Final validation requirement

All cache results remain **SCREENING**. Any candidate strategy selected from cache screening must be re-run through fresh Nautilus replay, preferably native execution mode once applicable, before it can be considered validation-grade.

---

## 9. Acceptance criteria

| ID | Criterion |
|---|---|
| AC1 | `scripts/build_cache_nautilus.py` and `run_backtest_nautilus.py --use-nautilus-cache` use the same Nautilus-native cache contract/path by default |
| AC2 | Default Nautilus-native cache path is `data/nautilus_indicator_cache/btcusdt_precise` |
| AC3 | Active Nautilus cache reads validate date, symbol, code hash, actor plan hash, and execution mode |
| AC4 | Stale cache hard-fails with a clear error and does not produce screening metrics |
| AC5 | Missing requested cache days hard-fail with a clear error and are not silently skipped |
| AC6 | Cache snapshots used for evaluation are captured at strategy evaluation boundaries, not only final EOD state |
| AC7 | Cache-mode metrics include `result_class=SCREENING` and `cache_source=nautilus_native` |
| AC8 | Metrics include cache coverage/key metadata sufficient to audit the run |
| AC9 | `--use-indicator-cache` remains available as `legacy_indicator_bridge` and is not confused with Nautilus-native cache |
| AC10 | No `backend/` legacy code is modified for Slice A |
| AC11 | Tests cover builder/evaluator alignment, stale rejection, missing-day rejection, screening classification, and deterministic cache-mode output |
| AC12 | No indicator math, strategy rules, fill model, or order execution semantics change |
| AC13 | Proposal/spec/design continue to state that cache results are screening and fresh Nautilus replay is required for final validation |

---

## 10. Success criteria

The slice is successful when a developer/operator can:

1. build Nautilus-native cache with the documented Nautilus cache builder;
2. evaluate the same date range with `--use-nautilus-cache` without path/schema mismatch;
3. see hard failures for stale or missing cache data;
4. inspect `metrics.json` and know the result is `SCREENING`, which cache source was used, and which cache key/coverage applied;
5. confidently rerun promising candidates through fresh Nautilus replay for final validation.

---

## 11. Rollback plan

Rollback is straightforward because Slice A should not change trading math or persisted domain state:

1. Revert changes to Nautilus cache storage/evaluator wiring.
2. Revert `scripts/build_cache_nautilus.py` / `scripts/run_backtest_nautilus.py` cache-mode changes.
3. Revert new or changed cache contract tests.
4. Continue using fresh Nautilus replay and/or existing legacy bridge behavior.
5. Delete any newly generated files under `data/nautilus_indicator_cache/` if they are incompatible with the reverted code.

Rollback should affect only cache screening workflows and metadata, not fresh backtest execution.

---

## 12. Risks and mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| Slice A exceeds 400 changed lines | Review burden grows | Keep API/UI/docs out of Slice A; split into A1/A2 if needed |
| Snapshot boundary mismatch persists | Cache screening diverges from fresh replay | Acceptance requires evaluation-boundary snapshots and tests |
| Manual wiring drifts from fresh strategy path | Cache signals differ from fresh replay | Prefer shared builder/wiring where feasible; add parity/determinism tests |
| Hard-fail behavior interrupts users used to fallback | Safer but less convenient cache runs | Clear errors; future explicit fallback flag can be proposed separately |
| Legacy and Nautilus cache names remain confusing | Operational mistakes | Physically separate directories and explicit `cache_source` metadata |
| Benchmark timing accidentally influences decisions | Fidelity violation | Wall-clock allowed only in telemetry, never signal/order paths |

---

## 13. Review workload forecast and slicing recommendation

A full consolidation including backend cache, CLI, API, UI, tests, docs, and benchmark playbook will likely exceed the **400 changed-line** review budget.

Recommended implementation plan:

### Slice A — Backend/CLI cache contract (this proposal)

Target: ~350-450 changed lines. If implementation forecast exceeds 400 lines, split further:

- **A1:** storage/path/key alignment and builder/evaluator compatibility;
- **A2:** hard-fail semantics, metadata, and tests.

### Slice B — API/UI cache mode clarity

Expose explicit modes:

- `none`;
- `legacy_indicator_bridge`;
- `nautilus_native`.

Keep backward compatibility for `use_indicator_cache` if still needed, but label it as legacy bridge. Add UI warnings that cache is for screening only.

### Slice C — Docs and screening benchmark playbook

Update docs/specs after behavior is locked:

- fresh compat replay command;
- fresh native replay command;
- Nautilus cache build command;
- Nautilus cache evaluation command;
- legacy bridge comparison command if retained;
- heavy parity gate command and expected duration;
- expected `result_class` / `cache_source` outputs;
- data assumptions and `.venv-nautilus` requirement.

### Slice D — Nautilus-native batch screening benchmarks (optional follow-up)

Only after the single-strategy cache contract is stable, consider a multi-strategy or batch evaluator for true hunt-at-scale benchmarks.

---

## 14. Recommendation

Proceed to `spec` for Slice A only.

Do not implement API/UI/docs polish in the first slice unless the design forecast proves it can stay near the review budget. Above all, keep cache results labeled `SCREENING` and require fresh Nautilus replay for final validation.
