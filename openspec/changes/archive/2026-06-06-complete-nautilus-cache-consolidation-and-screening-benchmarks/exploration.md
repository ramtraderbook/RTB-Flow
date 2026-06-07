# Exploration: Complete Nautilus Cache Consolidation and Screening Benchmarks

**Date:** 2026-06-05
**Change ID:** `complete-nautilus-cache-consolidation-and-screening-benchmarks`
**Phase:** SDD explore
**Scope guard:** Exploration only. No implementation. No trading math, strategy logic, or fill model changes recommended.

---

## Executive Summary

The Nautilus cache surface is currently split across three partially overlapping implementations/names:

1. **Canonical-by-doc/spec cache:** `backend_nautilus/backtest/cache.py` with strict keying (`date + symbol + code_hash + actor_plan_hash + execution_mode`) and stale rejection.
2. **Actually used Nautilus-native eval path:** `backend_nautilus/backtest/nautilus_cache.py` + `nautilus_cache_evaluator.py`, with simple `YYYY-MM-DD.pkl.gz` files and code-hash warning only.
3. **Legacy bridge path:** `backend_nautilus/backtest/legacy_cache_bridge.py`, consuming legacy `backend/` indicator cache at `data/indicator_cache/{symbol}_{mode}/`.

The biggest discovery: `scripts/build_cache_nautilus.py` writes via the strict `CacheStorage` implementation by default to `data/indicator_cache/btcusdt_precise`, while `run_backtest_nautilus.py --use-nautilus-cache` reads via `NautilusCacheStorage` from `data/nautilus_indicator_cache/btcusdt_precise`. As written, the documented Nautilus cache build command does not obviously feed the CLI Nautilus-native cache evaluator. API/UI currently expose only `use_indicator_cache`, which maps to the legacy bridge, while the UI result renderer can display `nautilus_native` metadata if it arrives from CLI output.

Recommended next proposal: consolidate the active Nautilus-native cache contract around one canonical storage/evaluator path, make stale/missing cache behavior non-silent, expose cache source/mode explicitly in API/UI, and document/run reproducible screening benchmarks. Keep all cache outputs classified as `SCREENING` and require fresh Nautilus replay for final validation.

---

## 1. Current Nautilus Cache Files, Scripts, API, UI, Docs, and Naming

### Backend Nautilus cache files

| File | Current role | Naming / format |
|---|---|---|
| `backend_nautilus/backtest/cache.py` | Canonical policy per `docs/NAUTILUS_BACKTESTER_USAGE.md` and OpenSpec `indicator-cache` spec. Provides `CacheKey`, `RegistrySnapshot`, `DayCache`, `CacheStorage`, `CacheReader`, `dates_missing_in_cache()`. | Default dir `data/indicator_cache/btcusdt_precise`. Strict filename: `YYYY-MM-DD__SYMBOL__code_hash__actor_plan_hash__execution_mode.pkl.gz`. Also tolerates legacy `YYYY-MM-DD.pkl.gz`. |
| `backend_nautilus/backtest/nautilus_cache.py` | Compatibility/experimental path per docs, but currently used by `nautilus_cache_evaluator.py` and the heavy E2E cache parity test. Provides `NautilusCacheStorage` and `build_nautilus_cache()`. | Default dir `data/nautilus_indicator_cache/btcusdt_precise`. Simple filename: `YYYY-MM-DD.pkl.gz`. Stores `date`, `snapshots`, `code_hash`, `total_ticks`; no actor-plan or execution-mode key. |
| `backend_nautilus/backtest/nautilus_cache_evaluator.py` | CLI `--use-nautilus-cache` evaluator. Manually wires `YAMLSignalStrategy`, loads `NautilusCacheStorage`, feeds snapshots, runs `TradeSimulator`, returns metrics with `cache_source=nautilus_native`. | Reads `data/nautilus_indicator_cache/btcusdt_precise` unless a caller passes `cache_dir` internally. CLI exposes no `--cache-dir` for this path. |
| `backend_nautilus/backtest/legacy_cache_bridge.py` | Compatibility bridge from legacy cache files into Nautilus strategy evaluation. | Reads `data/indicator_cache/btcusdt_precise/YYYY-MM-DD.pkl.gz`, expects legacy event stream with `seg` + `eval` events. |
| `backend_nautilus/backtest/bar_snapshot_actor.py` | Captures registry snapshots on 5m bars during Nautilus replay. Used by `build_nautilus_cache()` in `nautilus_cache.py`. | Snapshot dicts include `ts_event_ns`, `ts_event_ms`, and flat registry `values`. |

### Scripts

| Script | Current role | Notes |
|---|---|---|
| `scripts/build_cache_nautilus.py` | Documented Nautilus cache builder. Uses `backend_nautilus.backtest.cache.CacheStorage`. | Default cache dir is `data/indicator_cache/btcusdt_precise`, not `data/nautilus_indicator_cache/btcusdt_precise`. Despite comments about 5m bar intervals, current implementation captures one final end-of-day `RegistrySnapshot` per day after `engine.run()`. It does not integrate with CLI `--use-nautilus-cache` reader. |
| `scripts/run_backtest_nautilus.py` | Main Nautilus runner. Supports `--use-nautilus-cache` and `--use-indicator-cache`. | `--use-nautilus-cache` calls `evaluate_from_nautilus_cache()`; `--use-indicator-cache` calls `run_cached_backtest()` legacy bridge. Both annotate result as `SCREENING`. |
| `scripts/build_cache_incremental.py` | Legacy backend cache builder with continuous chunks + warmup + workers. | Builds `data/indicator_cache/{symbol}_{mode}/YYYY-MM-DD.pkl.gz` event-stream files for legacy cache and Generator. |
| `scripts/profile_cache_replay.py` | Legacy cache profiling helper. | Uses `backend.backtest.indicator_cache.replay_strategy_from_cache`; not Nautilus-native. |

### API/UI

| Surface | Current state |
|---|---|
| `backend_nautilus/api/backtest_routes.py` | Request body has `use_indicator_cache: bool` only. If true, subprocess appends `--use-indicator-cache` (legacy bridge). No request field maps to `--use-nautilus-cache`. Result endpoint passes through `result_class`, `gate_status`, `gate_metadata`, `cache_source`, `actor_plan`, `cache_stats` from `metrics.json`. |
| `frontend/src/components/nautilus/NautilusPanel.jsx` | Advanced checkbox label is `use indicator cache`; payload field is `use_indicator_cache`, so it invokes legacy bridge through API. Result rendering handles `cache_stats.cache_mode === 'nautilus_native'` if present, but UI does not provide a Nautilus-native cache selection/build flow. Displays `SCREENING` warning. |
| `backend/api/cache_routes.py` + `frontend/src/components/generator/CachePanel.jsx` | Legacy `Indicator Cache` management UI/API for Generator/legacy cache. Builds via `scripts/build_cache_incremental.py`. Not Nautilus-native. |

### Docs/OpenSpec

| Artifact | Current statement |
|---|---|
| `openspec/specs/indicator-cache/spec.md` | Defines Nautilus indicator cache as strict filtered read layer keyed by date/symbol/code hash/actor plan/execution mode; cache is screening only; stale cache must not produce results silently. |
| `docs/NAUTILUS_BACKTESTER_USAGE.md` | Defines result classes and cache sources. Says `backend_nautilus/backtest/cache.py` is canonical and `nautilus_cache.py` is compatibility/experimental. Documents `scripts/build_cache_nautilus.py` build command. |
| `docs/INDICATOR_CACHE.md` | Legacy Indicator Stream Cache docs: `data/indicator_cache/btcusdt_precise`, build via `scripts/build_cache_incremental.py`, Generator auto-detect, Capa 1/2/3, legacy tests. |
| Archived foundation artifacts | Already identify cache confusion as follow-up scope and require cache output to remain `SCREENING`. |

---

## 2. Canonical vs Legacy/Compat for Cache

### Canonical intent

- OpenSpec and `docs/NAUTILUS_BACKTESTER_USAGE.md` make `backend_nautilus/backtest/cache.py` the **canonical Nautilus cache policy**.
- Canonical key components: `date`, `symbol`, `code_hash`, `actor_plan_hash`, `execution_mode`.
- Canonical stale behavior: reject stale cache and force fresh replay / no silent stale result.
- Canonical use: screening only, never final edge proof.

### Actual active paths

- `run_backtest_nautilus.py --use-nautilus-cache` currently uses `nautilus_cache.py` / `nautilus_cache_evaluator.py`, not canonical `cache.py`.
- `run_backtest_nautilus.py --use-indicator-cache` uses legacy cache bridge.
- API/UI only expose the legacy bridge flag.
- Generator cache API/UI/docs are legacy `backend/` cache, not Nautilus-native.

### Compatibility/legacy definitions to preserve

- `legacy_indicator_bridge`: compatibility path for existing legacy cache files and Generator-era workflows.
- `nautilus_cache.py`: currently documented as compatibility/experimental; either it should become a thin wrapper over canonical `cache.py` or remain clearly deprecated and removed from active CLI usage.
- `backend/` indicator cache remains useful for Generator/hunt-at-scale but is not canonical for Nautilus migration truth.

---

## 3. Existing Tests Around Cache, Stale Rejection, Determinism, Batch Isolation, API/UI Metadata

### Nautilus-native cache tests

| Test file | Coverage |
|---|---|
| `backend_nautilus/tests/test_cache_parity.py` | `CacheStorage` roundtrip strict tolerance; stale code hash rejection/warning in `cache.py`; `CacheReader` snapshot replay parity at `1e-10`; heavy 3-day E2E cache-vs-fresh parity using `build_nautilus_cache()` + `evaluate_from_nautilus_cache()` from the compatibility path. |
| `backend_nautilus/tests/test_incremental_build.py` | `dates_missing_in_cache()` idempotence and missing-date detection for strict `CacheStorage`. |
| `backend_nautilus/tests/test_no_wall_clock_backtest_paths.py` | AST wall-clock scanner for `signals`, `indicators`, `backtest`; allowlists `backend_nautilus/backtest/nautilus_cache.py` for perf telemetry/cache capture timestamp. Runtime monkeypatch catches wall-clock in bounded replay. |
| `backend_nautilus/tests/test_backtest_determinism.py` | Fresh Nautilus compat/native determinism x3, metrics equality, coverage validation. Does not specifically assert cache determinism. |
| `backend_nautilus/tests/test_determinism_nautilus_fill.py` | Native fill bounded determinism for metrics/trades/equity/fees. |

### CLI/API metadata tests

| Test file | Coverage |
|---|---|
| `backend_nautilus/tests/test_run_backtest_nautilus.py` | Result classification helpers: any cache -> `SCREENING`, fresh native passed -> `VALIDATED`, fresh native untested -> `EXPERIMENTAL`, fresh compat -> `VALIDATED`; `_annotate_result_class()` writes `cache_source`. |
| `backend_nautilus/tests/test_api_backtest.py` | API subprocess command includes advanced flags and `--use-indicator-cache`; result endpoint passes through `result_class`, `gate_status`, `gate_metadata`, `cache_source`, `cache_stats`. No API test maps to `--use-nautilus-cache`. |

### Legacy cache tests still relevant for comparison

| Test file | Coverage |
|---|---|
| `backend/tests/test_indicator_cache_fidelity.py` | Legacy cache full replay vs cache replay bit-exact trade parity. |
| `backend/tests/test_indicator_cache_multi.py` | Legacy Capa 2 multi-strategy eval matches single-strategy eval; protects batch isolation / no cross-contamination. |
| `frontend/src/components/generator/CachePanel.test.jsx` | Legacy Generator cache UI coverage/status/build payload. |

### Test gap summary

- No explicit Nautilus cache determinism x3 test.
- No Nautilus-native multi-strategy/batch isolation test (there is no Nautilus-native batch evaluator yet).
- No API field for Nautilus-native cache and no API test for it.
- No NautilusPanel Vitest asserting cache-mode labels/warnings.
- Active CLI Nautilus cache path uses compatibility storage; strict stale rejection tests exercise `cache.py`, not the actual `--use-nautilus-cache` path.

---

## 4. Benchmark Commands and Data Assumptions Already Documented

`docs/NAUTILUS_BACKTESTER_USAGE.md` documents:

1. **Fidelity gates**
   ```bash
   C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
       scripts/run_fidelity_gates.py
   ```
   Expected: `GATE_PASS all`, `nautilus_trader_available=true`.

2. **Bounded compat fresh replay**
   ```bash
   C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
       scripts/run_backtest_nautilus.py \
       --strategy 05152026_diagnostic_vwap_tap_fidelity \
       --from 2026-03-10 --to 2026-03-10 \
       --max-ticks 10000
   ```
   Expected: exit 0, `result_class=VALIDATED`, `cache_source=none`, 1+ trades.

3. **Bounded native fresh replay**
   ```bash
   C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
       scripts/run_backtest_nautilus.py \
       --strategy 05152026_diagnostic_vwap_tap_fidelity \
       --from 2026-03-10 --to 2026-03-10 \
       --execution-mode nautilus_trade_fill --force-native \
       --max-ticks 10000
   ```
   Expected: exit 0, `result_class=VALIDATED`, `cache_source=none`, `native_fills_count >= 1`.

4. **Cache build**
   ```bash
   C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
       scripts/build_cache_nautilus.py \
       --from 2026-03-01 --to 2026-03-31 \
       --chunk-days 30 --warmup-days 14
   ```
   Explicitly labeled screening infrastructure.

5. **Heavy parity expectation**
   - `backend_nautilus/tests/test_cache_parity.py` full 3-day gate is documented as heavy: roughly 30-45 minutes in recent local runs.

Data assumptions:

- Nautilus benchmark commands assume `.venv-nautilus` Python and local aggTrades data for `2026-03-10` and cache ranges.
- Existing tests also use fixture fallback for selected 2026-03-10 data where available.
- Legacy `docs/INDICATOR_CACHE.md` documents broader performance assumptions for legacy cache / Generator at `data/indicator_cache/btcusdt_precise`.

Gap: usage docs show cache build but not a verified `--use-nautilus-cache` evaluation command tied to the same cache directory/format.

---

## 5. Risks to Fidelity and Determinism

| Risk | Impact | Evidence / mitigation direction |
|---|---|---|
| Split cache implementations | Operators may build one cache and evaluate another; tests may pass against a path different from CLI docs. | `build_cache_nautilus.py` writes strict `CacheStorage`; `--use-nautilus-cache` reads `NautilusCacheStorage`. Consolidate active path. |
| Active Nautilus evaluator does not enforce strict key | Stale/partial/wrong-plan cache can produce screening output silently or with only verbose warning. | `nautilus_cache_evaluator.py` checks stale list but `NautilusCacheStorage.load()` does not reject by hash; no actor-plan/execution-mode key. Use `CacheKey` and reject stale. |
| Default directory collision/ambiguity | `data/indicator_cache/btcusdt_precise` hosts legacy cache and strict Nautilus files with different schemas. | `CacheStorage` supports both strict and legacy filenames; legacy bridge expects legacy schema. Prefer distinct Nautilus dir or explicit source in filename/API. |
| EOD vs 5m snapshot inconsistency | A cache built from one snapshot/day cannot be equivalent to bar-boundary strategy evaluation. | `scripts/build_cache_nautilus.py` currently creates one end-of-day snapshot; `build_nautilus_cache()` uses `BarSnapshotActor`. Align builder with actual evaluator/parity. |
| Manual strategy wiring in cache evaluators | Drift from `engine_runner.build_strategy()` can silently change signal/exit semantics. | Both cache evaluators manually wire strategy internals. Scope should avoid math changes but add parity tests and/or shared builder where possible. |
| Missing cache days skipped | Partial ranges can look like valid screening over a smaller period. | `evaluate_from_nautilus_cache()` logs miss and skips; legacy branch warns and errors only if no cached days. Proposal should make coverage explicit and optionally block unless full requested range covered. |
| Warmup/chunk semantics | Cross-day indicators can be wrong if cache starts cold or chunk warmup is not represented in metadata. | Legacy builder documents warmup; Nautilus strict key can include actor plan and metadata. Proposal should preserve/record warmup info, not alter indicators. |
| Wall-clock leaks | Cache metadata/perf timing must not affect strategy decisions. | `nautilus_cache.py` is allowlisted for telemetry/capture timestamp; any new cache decision path must remain sim-time based. |
| Cache result mistaken for edge proof | False confidence in strategy selection. | Foundation change already labels cache as `SCREENING`; keep warning in CLI/API/UI/docs. |

---

## 6. Recommended Scope for Proposal

### Include in this SDD slice

1. **Declare one active Nautilus-native cache contract**
   - Make `backend_nautilus/backtest/cache.py` the active CLI/evaluator storage, or explicitly demote it and update docs/spec. Recommendation: use `cache.py` as active canonical path because it already matches OpenSpec.
   - Define file naming and directory policy unambiguously.
   - Preserve `legacy_indicator_bridge` as compatibility only.

2. **Connect builder and evaluator**
   - Ensure `scripts/build_cache_nautilus.py` builds the same format/path that `run_backtest_nautilus.py --use-nautilus-cache` reads.
   - Ensure snapshots are at strategy evaluation boundaries (5m/bar snapshots), not just final EOD.
   - Add a CLI `--cache-dir` only if needed for tests/operators.

3. **Strict stale/missing behavior for active Nautilus cache**
   - Reject stale code hash / actor plan / execution mode for `--use-nautilus-cache`.
   - Do not silently skip missing days. Either block with clear error or force fresh replay and label `cache_stats` with misses/fallback; decide in proposal.
   - Include cache key/source/coverage metadata in `metrics.json`.

4. **API/UI cache source clarity**
   - Replace or extend boolean `use_indicator_cache` with explicit cache mode intent, e.g. `cache_mode: none | legacy_indicator_bridge | nautilus_native`.
   - Keep backward-compatible `use_indicator_cache` if needed, but label as legacy bridge.
   - UI label should say `Use cache for screening` and display actual `cache_source` returned by backend.

5. **Screening benchmark procedure**
   - Document commands for: fresh compat replay, fresh native replay, Nautilus cache build, Nautilus cache eval, legacy bridge eval if retained, and heavy parity gate.
   - Add expected data assumptions and expected `result_class/cache_source` outputs.
   - Optional small benchmark helper is okay only if it is lightweight and does not change trading behavior.

6. **Tests**
   - Active CLI cache path consumes cache built by the documented builder.
   - Active cache path rejects stale key components.
   - Cache result remains `SCREENING` with correct `cache_source`.
   - API maps explicit Nautilus cache mode to `--use-nautilus-cache`.
   - UI warning/badge renders cache source/mode.
   - Keep heavy 3-day parity as on-demand/manual gate; add fast unit/smoke tests for default suite.

### Exclude from this SDD slice

- Any indicator math changes.
- Strategy condition/evaluation changes except shared wiring needed to prevent drift.
- Fill model, order model, native execution, L2/depth, paper/live, or Binance execution changes.
- Making cache results `VALIDATED`.
- Migrating Generator/legacy cache Capa 2/3 to Nautilus-native batch evaluation.
- Large deletion of legacy cache files before compatibility path is stable.
- Frontend build.

---

## 7. Review Workload Forecast and Likely Files Affected

### Likely files

| Area | Files |
|---|---|
| Cache backend | `backend_nautilus/backtest/cache.py`, `backend_nautilus/backtest/nautilus_cache.py`, `backend_nautilus/backtest/nautilus_cache_evaluator.py`, `backend_nautilus/backtest/legacy_cache_bridge.py`, `backend_nautilus/backtest/bar_snapshot_actor.py` |
| CLI/scripts | `scripts/build_cache_nautilus.py`, `scripts/run_backtest_nautilus.py` |
| API | `backend_nautilus/api/backtest_routes.py` |
| UI | `frontend/src/components/nautilus/NautilusPanel.jsx` |
| Tests | `backend_nautilus/tests/test_cache_parity.py`, `backend_nautilus/tests/test_incremental_build.py`, `backend_nautilus/tests/test_run_backtest_nautilus.py`, `backend_nautilus/tests/test_api_backtest.py`, possible new NautilusPanel Vitest test |
| Docs/spec | `docs/NAUTILUS_BACKTESTER_USAGE.md`, `docs/INDICATOR_CACHE.md`, OpenSpec `indicator-cache` spec/change spec |

### Review budget forecast

A full consolidation touching backend cache, CLI, API, UI, tests, and docs will likely exceed **400 changed lines**.

Recommended review slicing if apply proceeds:

1. **Slice A — Backend/CLI cache contract (target ~350-450 lines)**
   - Align builder/evaluator/storage.
   - Add stale/missing tests and CLI unit/smoke coverage.

2. **Slice B — API/UI cache mode clarity (target ~250-350 lines)**
   - Explicit cache mode request field, backward compatibility, UI label/warning tests.

3. **Slice C — Docs/benchmarks/spec sync (target ~150-250 lines)**
   - Update benchmark commands and cache source docs after behavior is locked.

If the proposal must fit one PR under 400 changed lines, prefer Slice A plus minimal docs only, and defer API/UI polish.

---

## 8. Open Product/Design Questions for Proposal

1. Should `--use-nautilus-cache` **block** on missing/stale days, or fall back to fresh replay and report mixed provenance?
   - Recommendation: block or require an explicit `--allow-cache-miss-fallback`; mixed provenance is dangerous for screening metrics.

2. Should Nautilus-native cache live under `data/nautilus_indicator_cache/...` or share `data/indicator_cache/...` with strict filenames?
   - Recommendation: use a distinct Nautilus dir unless legacy compatibility requires shared storage; avoid schema collision.

3. Should API expose both `legacy_indicator_bridge` and `nautilus_native`, or only one safe `screening_cache` abstraction?
   - Recommendation: expose explicit mode for auditability, but make UI wording human-friendly: `Use cache for screening`.

4. Should `nautilus_cache.py` remain as compatibility wrapper or be removed from active path?
   - Recommendation: keep as thin deprecated wrapper for one slice; do not delete until tests and docs are updated.

---

## Explore Verdict

Proceed to proposal for `complete-nautilus-cache-consolidation-and-screening-benchmarks`.

The proposal should focus on cache contract consolidation, active-path stale rejection, API/UI naming clarity, and reproducible screening benchmarks. It should not change trading math, fill models, or final validation semantics.

---

## Persistence Note

Memory tools were not available in this delegated session, so significant discoveries were recorded in this OpenSpec artifact only.
