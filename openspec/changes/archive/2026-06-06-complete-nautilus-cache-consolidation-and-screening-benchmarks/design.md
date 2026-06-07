# Design: Complete Nautilus Cache Consolidation and Screening Benchmarks — Slice A

**Change ID:** `complete-nautilus-cache-consolidation-and-screening-benchmarks`  
**Phase:** SDD design  
**Slice:** A — backend/CLI/cache contract only  
**Date:** 2026-06-05  
**Status:** Proposed design; no implementation in this phase

---

## 1. Executive Summary

Slice A will consolidate the active Nautilus-native cache path around the strict cache contract already modeled in `backend_nautilus/backtest/cache.py`.

The chosen migration path is:

1. Make `cache.py` the active storage, key, metadata, and validation layer.
2. Convert `nautilus_cache.py` from a divergent storage implementation into a compatibility facade/builder that writes canonical `DayCache` artifacts.
3. Update `nautilus_cache_evaluator.py` to read canonical `CacheStorage` artifacts and hard-fail on stale, missing, wrong-plan, wrong-mode, or invalid boundary data.
4. Update `scripts/build_cache_nautilus.py` and `scripts/run_backtest_nautilus.py --use-nautilus-cache` so their default path and schema match: `data/nautilus_indicator_cache/btcusdt_precise`.
5. Preserve `--use-indicator-cache` and `legacy_cache_bridge.py` as a separate compatibility path with `cache_source=legacy_indicator_bridge`.

All cache results remain `SCREENING`. Fresh Nautilus replay remains mandatory for final validation.

---

## 2. Goals and Non-Goals

### Goals

- Align the documented Nautilus cache builder with the active `--use-nautilus-cache` evaluator.
- Use a physically separate default Nautilus cache directory: `data/nautilus_indicator_cache/btcusdt_precise`.
- Validate every cache artifact against `date`, `symbol`, `code_hash`, `actor_plan_hash`, and `execution_mode`.
- Hard-fail cache-mode runs on stale or missing cache; no silent skip and no mixed fallback.
- Store snapshots at strategy evaluation boundaries, not one final end-of-day state.
- Emit auditable `SCREENING` metrics with cache coverage/key metadata.
- Keep legacy cache bridge separate.

### Non-goals / Explicitly Out of Scope

- No trading math changes.
- No YAML strategy logic changes.
- No fill model, order semantics, paper/live, L2/depth, Binance execution, or legacy `backend/` changes.
- No API/UI explicit mode work in Slice A.
- No Generator/legacy cache migration.
- No cache result promotion to `VALIDATED`.
- No implicit fallback from cache to fresh replay.

---

## 3. Architecture Decision

### Decision: activate `cache.py`; make `nautilus_cache.py` a wrapper/facade

`backend_nautilus/backtest/cache.py` will be the canonical active storage and validation contract because it already matches OpenSpec intent:

- strict `CacheKey`;
- hash-keyed filenames;
- `DayCache` and `RegistrySnapshot` model;
- stale rejection behavior.

`backend_nautilus/backtest/nautilus_cache.py` should not keep a second storage policy. It may retain public compatibility names such as `build_nautilus_cache()` for tests and callers, but internally it should construct canonical `CacheKey`/`DayCache` and persist through `CacheStorage`.

### Rationale

- Lowest-risk migration: preserve existing imports while removing divergent behavior.
- Avoids physical/schema collision with legacy cache.
- Lets tests target the same path used by CLI.
- Keeps rollback simple: revert wrapper/evaluator/CLI changes without affecting fresh replay.

### Rejected alternatives

| Alternative | Reason rejected |
|---|---|
| Keep `nautilus_cache.py` as active storage and adapt `cache.py` around it | Would discard the stricter key contract already in specs and keep weak stale behavior. |
| Delete `nautilus_cache.py` immediately | Unnecessarily risky; existing tests import `build_nautilus_cache()`. A thin facade is safer for one slice. |
| Share `data/indicator_cache/btcusdt_precise` with legacy files | Operationally ambiguous and risks reading the wrong schema. |
| Mixed cache/fresh fallback | Violates binding constraint and can produce misleading metrics over mixed provenance. |

---

## 4. Canonical Data Model

### 4.1 Cache key

Canonical key remains:

```python
@dataclass(frozen=True)
class CacheKey:
    date: str              # YYYY-MM-DD, UTC day
    symbol: str            # uppercase, e.g. BTCUSDT
    code_hash: str         # stable hash of cache-relevant Nautilus indicator code
    actor_plan_hash: str   # stable hash of actor plan metadata used to build snapshots
    execution_mode: str    # compat_fixed_slippage for Slice A cache evaluation
```

Filename format:

```text
YYYY-MM-DD__BTCUSDT__<code_hash>__<actor_plan_hash>__<execution_mode>.pkl.gz
```

Default cache directory:

```text
data/nautilus_indicator_cache/btcusdt_precise
```

### 4.2 Actor plan hash

Slice A should use a deterministic actor-plan hash helper, for example:

```text
actor_plan_hash = sha256(json.dumps(actor_plan.to_metadata(), sort_keys=True)).hexdigest()[:16]
```

For the first safe Slice A default, the active Nautilus-native cache contract should prefer the **full canonical actor plan** so the documented builder default can feed any single-strategy cache evaluation. Targeted strategy-specific actor plans may remain a later optimization unless both builder and evaluator are explicitly configured to request the same targeted plan.

Required metadata must record both:

- `actor_plan_hash` — validation key;
- `actor_plan` — JSON metadata for auditability, including actor names.

### 4.3 Code hash

`code_hash` should remain deterministic and should cover cache-relevant Nautilus code that can change published registry values. At minimum:

- `backend_nautilus/indicators/general/**/*.py`;
- `backend_nautilus/indicators/orderflow/**/*.py`;
- `backend_nautilus/indicators/technical/**/*.py`.

If implementation touches snapshot extraction logic, include either the snapshot schema version or `cache_schema_version` so evaluator rejects incompatible cache without over-broad indicator invalidation.

### 4.4 Day cache payload

Canonical stored payload should be versioned:

```python
{
    "schema_version": 1,
    "source": "nautilus_native",
    "key": {
        "date": "2026-03-10",
        "symbol": "BTCUSDT",
        "code_hash": "...",
        "actor_plan_hash": "...",
        "execution_mode": "compat_fixed_slippage",
    },
    "metadata": {
        "cache_dir": "data/nautilus_indicator_cache/btcusdt_precise",
        "builder": "scripts/build_cache_nautilus.py",
        "mode": "precise",
        "snapshot_boundary": "5m_bar_close",
        "warmup_days": 14,
        "chunk_days": 30,
        "actor_plan": {...},
        "cache_schema_version": 1,
    },
    "snapshots": [
        (timestamp_ms, values, snapshot_metadata),
    ],
    "total_ticks": 1234567,
    "timeframes": ["5m", "15m", "1h", "4h", "1D"],
}
```

### 4.5 Snapshot validity

Each snapshot MUST include:

- deterministic event timestamp: `timestamp_ms` from Nautilus bar `ts_event`, not wall-clock;
- `values`: flat registry values copied from `RegistryAdapter._store` / canonical getter;
- snapshot metadata with `boundary="5m_bar_close"` or equivalent.

A day with only a single end-of-day snapshot MUST be invalid for cache-mode strategy evaluation unless the day truly contains one strategy boundary. Practically, evaluator should reject `len(snapshots) <= 1` for a normal trading day unless test fixtures explicitly mark a synthetic case.

---

## 5. Builder Flow

### 5.1 Nautilus integration

The builder continues to use NautilusTrader `BacktestEngine` with:

- instrument: `BTCUSDT-PERP.BINANCE`;
- venue: `BINANCE`;
- account type: `MARGIN`;
- OMS: `NETTING`;
- actors from `backend_nautilus.backtest.engine_runner.build_raw_actors_and_strategy()`;
- `BarSnapshotActor` added after indicator actors and before/alongside strategy lifecycle so registry values are captured at 5m bar boundaries.

No execution semantics are changed. The strategy may exist in the engine for lifecycle compatibility, but cache capture is registry snapshot infrastructure only.

### 5.2 Boundary capture strategy

Use `BarSnapshotActor` as the single boundary-capture mechanism:

- subscribes to 5-minute LAST bars for `BTCUSDT-PERP.BINANCE`;
- on every matching `Bar`, copies registry state;
- stores `ts_event_ms = bar.ts_event // 1_000_000`;
- clears in-memory snapshots after saving each target day.

Do not synthesize a final EOD-only snapshot in `scripts/build_cache_nautilus.py`.

### 5.3 Chunk and warmup behavior

Builder processes continuous chunks:

1. Compute requested save days `[date_from, date_to]`.
2. For each chunk, prepend warmup days where configured.
3. Replay warmup + target days continuously through one engine instance for that chunk.
4. Save only target days.
5. Persist warmup/chunk settings in day metadata.

This preserves cross-day accumulators while keeping stored coverage auditable.

### 5.4 Builder sequence

```mermaid
sequenceDiagram
    autonumber
    participant CLI as build_cache_nautilus.py
    participant Resolver as CacheContextResolver
    participant Engine as Nautilus BacktestEngine
    participant Actors as Nautilus Indicator Actors 3.0/3.1/3.3
    participant Snap as BarSnapshotActor
    participant Store as CacheStorage(cache.py)

    CLI->>Resolver: resolve symbol/date/code_hash/actor_plan_hash/execution_mode
    Resolver-->>CLI: CacheKey template + metadata
    CLI->>Engine: create venue BINANCE, MARGIN/NETTING, BTCUSDT-PERP instrument
    CLI->>Actors: build raw actors with canonical actor plan
    CLI->>Engine: add actors, add BarSnapshotActor, add strategy/lifecycle
    loop each continuous chunk/day
        CLI->>Engine: add TradeTicks + 5m Bars from aggTrades
        Engine->>Actors: dispatch ticks/bars in event-time order
        Actors->>Snap: registry populated before 5m capture
        Snap->>Snap: capture snapshot at bar.ts_event
        CLI->>Store: save DayCache for target day with strict CacheKey
    end
    Store-->>CLI: canonical .pkl.gz artifacts under data/nautilus_indicator_cache/btcusdt_precise
```

---

## 6. Evaluator Flow

### 6.1 Strict validation

`evaluate_from_nautilus_cache()` must load through `CacheStorage` and validate full requested coverage before strategy evaluation begins.

Validation stages:

1. Resolve requested dates from `[date_from, date_to]`.
2. Compute requested `CacheKey` for every date.
3. Attempt strict load of every day.
4. If any day is missing, raise a clear missing-cache exception listing dates.
5. If any day has stale code/plan/mode/symbol/date, raise a clear stale-cache exception.
6. If any day has invalid boundary snapshots, raise a clear invalid-cache exception.
7. Only after all days pass validation, replay snapshots into the strategy.

No day may be skipped. No fresh replay may be mixed in.

### 6.2 Strategy wiring

To avoid drift, the cache evaluator should share as much existing wiring as possible with `engine_runner.build_strategy()` / `YAMLSignalStrategyConfig` rather than maintaining a private copy forever.

For Slice A, if a small shared helper is feasible, extract a private helper such as:

```python
def build_cache_eval_strategy(...):
    # wires RegistryBridge, MarketModeClassifier, ContextEvaluator,
    # TriggerEvaluator, TradeSimulator, ExitManager exactly like fresh compat path
```

If extraction would exceed Slice A risk, keep the current manual wiring but add tests comparing cache vs fresh outputs and leave a TODO to consolidate wiring in a follow-up.

### 6.3 Snapshot replay order

Replay snapshots in deterministic event-time order:

1. Sort days ascending.
2. Within each day, sort snapshots by `timestamp_ms` if not already sorted.
3. For each snapshot:
   - set non-`None` values into `RegistryAdapter`;
   - run exit checks using cached segment OHLC values;
   - evaluate strategy at `timestamp_ms`.
4. Reset daily strategy counters only at day boundary, as current evaluator does.
5. Call `strategy.on_stop()` once after all snapshots.

### 6.4 Evaluator sequence

```mermaid
sequenceDiagram
    autonumber
    participant CLI as run_backtest_nautilus.py --use-nautilus-cache
    participant Eval as nautilus_cache_evaluator.py
    participant Store as CacheStorage(cache.py)
    participant Strategy as YAMLSignalStrategy + TradeSimulator
    participant Metrics as BacktestMetrics

    CLI->>Eval: strategy/date range/config/cache_dir
    Eval->>Eval: resolve CacheKey for every requested day
    Eval->>Store: strict load all requested days
    alt missing/stale/invalid cache
        Store-->>Eval: validation failure
        Eval-->>CLI: raise CacheContractError before metrics
        CLI-->>CLI: exit non-zero with clear error
    else full valid coverage
        Store-->>Eval: DayCache[]
        Eval->>Strategy: wire deterministic cache-eval strategy
        loop snapshots in event-time order
            Eval->>Strategy: registry.set(values)
            Eval->>Strategy: exit checks + _evaluate(timestamp_ms)
        end
        Strategy-->>Eval: trades/equity/signals
        Eval->>Metrics: calculate metrics
        Eval-->>CLI: trades, metrics, strategy
        CLI->>Metrics: annotate result_class=SCREENING, cache_source=nautilus_native, cache_stats
    end
```

---

## 7. CLI Wiring and Metrics Annotation

### 7.1 `scripts/build_cache_nautilus.py`

Required behavior:

- default `--cache-dir` becomes `<PROJECT_ROOT>/data/nautilus_indicator_cache/btcusdt_precise`;
- no EOD-only snapshot path;
- uses canonical builder/facade that writes `CacheStorage` artifacts;
- dry-run prints exact cache directory and plan metadata;
- summary reports days cached, total ticks, snapshot count, and cache key context.

### 7.2 `scripts/run_backtest_nautilus.py`

Required behavior for `--use-nautilus-cache`:

- reads from default `data/nautilus_indicator_cache/btcusdt_precise`;
- accepts a `--cache-dir` override if needed for tests/operators;
- passes `execution_mode` into cache key resolution;
- hard-fails if `execution_mode` is not supported by cache mode. For Slice A, use `compat_fixed_slippage` only unless native cache semantics are explicitly added later;
- does not pre-filter to cached subsets;
- writes outputs only after evaluator succeeds.

### 7.3 Metrics contract

Successful Nautilus-native cache metrics MUST include:

```json
{
  "result_class": "SCREENING",
  "cache_source": "nautilus_native",
  "cache_stats": {
    "cache_mode": "nautilus_native",
    "cache_source": "nautilus_native",
    "cache_dir": "data/nautilus_indicator_cache/btcusdt_precise",
    "requested_dates": ["2026-03-10"],
    "validated_dates": ["2026-03-10"],
    "missing_dates": [],
    "stale_dates": [],
    "code_hash": "...",
    "actor_plan_hash": "...",
    "execution_mode": "compat_fixed_slippage",
    "schema_version": 1,
    "validation_status": "valid",
    "result_usage": "SCREENING_ONLY_FRESH_NAUTILUS_REPLAY_REQUIRED"
  }
}
```

Elapsed wall-clock timing may be present as telemetry, but must be excluded from determinism assertions or clearly kept outside trading metrics.

### 7.4 Error contract

Cache validation failures should exit non-zero and should not write successful metrics. Error text should include:

- cache mode: `nautilus_native`;
- cache directory;
- requested date range;
- missing/stale/invalid dates;
- expected key components where safe to print.

---

## 8. Legacy Bridge Separation

`--use-indicator-cache` remains compatibility-only:

- storage path remains `data/indicator_cache/{symbol}_precise`;
- evaluator remains `backend_nautilus/backtest/legacy_cache_bridge.py`;
- metrics keep `cache_source=legacy_indicator_bridge`;
- result class remains `SCREENING`;
- no legacy `backend/` files are modified in Slice A.

Nautilus-native cache must never read legacy simple `YYYY-MM-DD.pkl.gz` files as valid canonical artifacts. Any backward-compatibility loader in `cache.py` should be disabled for the Nautilus-native default directory or guarded so legacy-shaped files are rejected for `source=nautilus_native` evaluation.

---

## 9. Determinism and Fidelity Safeguards

### 9.1 Sim-time only for decisions

- Snapshot timestamps come from Nautilus event time (`bar.ts_event`), not `datetime.now()` or `time.monotonic()`.
- Strategy evaluation timestamps come from snapshot `timestamp_ms`.
- Daily reset uses snapshot/day boundaries, not wall-clock.

### 9.2 Wall-clock boundaries

Allowed wall-clock usage:

- CLI/report output directory naming already uses wall-clock and is outside trading decisions.
- Performance telemetry such as elapsed seconds may use `time.monotonic()`.

Forbidden wall-clock usage:

- cache keys;
- snapshot timestamps;
- indicator values;
- signal decisions;
- order/fill decisions;
- trading metrics.

If new cache files introduce `time.monotonic()`, update wall-clock AST allowlist only with a narrow comment proving it is telemetry-only.

### 9.3 Fidelity classification

- Cache screening accelerates strategy selection only.
- Cache output is not final edge proof.
- Fresh Nautilus replay remains required for validation-grade results.
- Native execution final validation remains governed by existing fidelity gates.

---

## 10. Test Design — RED/GREEN Expectations

Strict TDD applies. Add tests before implementation.

### 10.1 Unit/contract tests

Likely file: `backend_nautilus/tests/test_cache_contract.py` or extend `test_cache_parity.py`.

| Test | RED expectation before implementation | GREEN expectation after implementation |
|---|---|---|
| Default cache dir is Nautilus-native | Builder default points to `data/indicator_cache/...` | Builder/evaluator default to `data/nautilus_indicator_cache/btcusdt_precise` |
| Canonical storage roundtrip includes metadata/schema | Payload lacks required metadata | Roundtrip preserves key, metadata, schema, snapshots |
| Stale code hash hard-fails active evaluator | Evaluator warns/skips/continues | Evaluator raises cache-contract error before metrics |
| Missing day hard-fails active evaluator | Evaluator skips missing day | Evaluator errors and lists missing date(s) |
| EOD-only cache invalid | Current builder can produce single snapshot | Evaluator rejects invalid boundary artifact |
| Legacy-shaped file ignored by Nautilus-native path | `YYYY-MM-DD.pkl.gz` may be accepted | Nautilus-native evaluator rejects non-canonical source/schema |

### 10.2 Builder/evaluator alignment test

Likely file: `backend_nautilus/tests/test_cache_parity.py`.

- Build cache for a small fixture/date through the documented builder facade.
- Evaluate same range with `evaluate_from_nautilus_cache(cache_dir=tmp_path)`.
- Assert:
  - no path/schema mismatch;
  - `cache_source=nautilus_native`;
  - `result_class` is added by CLI helper or evaluator-level metadata is sufficient for CLI annotation;
  - snapshots count is greater than one for a real trading day.

### 10.3 Determinism test

- Use identical tmp cache and config.
- Run `evaluate_from_nautilus_cache()` three times.
- Compare deterministic fields:
  - metrics excluding elapsed telemetry;
  - trades;
  - equity curve;
  - cache key metadata.

### 10.4 CLI tests

Likely file: `backend_nautilus/tests/test_run_backtest_nautilus.py`.

Add fast tests where possible by monkeypatching evaluator or using tmp cache fixtures:

- `--help` shows `--use-nautilus-cache` and `--cache-dir`.
- `--use-nautilus-cache` passes cache dir to evaluator.
- cache-mode metrics are annotated `SCREENING` and `cache_source=nautilus_native`.
- evaluator error causes non-zero exit and no successful output contract.
- legacy bridge annotation remains `legacy_indicator_bridge`.

### 10.5 Heavy/on-demand parity

Keep or update the existing 3-day cache-vs-fresh test as a slow/manual gate. It should use the canonical builder/evaluator path after migration. Expected duration may remain high and should not block every quick edit unless already marked appropriately.

### 10.6 Wall-clock tests

Update `test_no_wall_clock_backtest_paths.py` only if new telemetry wall-clock calls appear in cache files. Any allowlist entry must state telemetry-only and must not cover signal/evaluation code.

---

## 11. Migration Plan

1. Add/adjust tests to capture the intended contract (RED).
2. Update `CACHE_DIR_DEFAULT` in `cache.py` to `data/nautilus_indicator_cache/btcusdt_precise`.
3. Extend `cache.py` with schema/source metadata and explicit validation errors.
4. Refactor `nautilus_cache.py` to write/read canonical `CacheStorage` via compatibility facade; keep `build_nautilus_cache()` import stable.
5. Refactor `scripts/build_cache_nautilus.py` away from EOD snapshot creation and into `BarSnapshotActor`/canonical storage flow.
6. Refactor `nautilus_cache_evaluator.py` to use `CacheStorage` and preflight all requested days before replay.
7. Add `--cache-dir` wiring to `run_backtest_nautilus.py` and annotate cache stats with key/coverage metadata.
8. Preserve `--use-indicator-cache` unchanged except for tests proving distinct metadata.
9. Run targeted Nautilus tests; do not build.

---

## 12. Rollback Plan

Rollback is limited to cache screening infrastructure:

1. Revert cache storage/evaluator/builder/CLI changes.
2. Revert new tests.
3. Continue using fresh Nautilus replay and/or existing legacy bridge.
4. Delete generated `data/nautilus_indicator_cache/` artifacts if incompatible with reverted code.

No fresh replay trading semantics or legacy backend behavior should require rollback because Slice A must not modify them.

---

## 13. Likely Files to Edit

### Backend/cache

- `backend_nautilus/backtest/cache.py`
- `backend_nautilus/backtest/nautilus_cache.py`
- `backend_nautilus/backtest/nautilus_cache_evaluator.py`
- `backend_nautilus/backtest/bar_snapshot_actor.py` only if metadata/schema additions are needed

### CLI/scripts

- `scripts/build_cache_nautilus.py`
- `scripts/run_backtest_nautilus.py`

### Tests

- `backend_nautilus/tests/test_cache_parity.py`
- `backend_nautilus/tests/test_incremental_build.py`
- `backend_nautilus/tests/test_run_backtest_nautilus.py`
- possible new `backend_nautilus/tests/test_cache_contract.py`
- possible update to `backend_nautilus/tests/test_no_wall_clock_backtest_paths.py` only for narrow telemetry allowlist changes

### Explicitly not in Slice A

- `backend/` legacy files
- `backend_nautilus/api/*`
- `frontend/*`
- docs benchmark playbook except minimal comments/help text if unavoidable

---

## 14. Review-Line Forecast

Estimated changed lines for Slice A as one backend/CLI/cache contract slice:

| Area | Forecast |
|---|---:|
| Cache model/storage/errors | 80–130 |
| `nautilus_cache.py` facade/builder alignment | 80–140 |
| Evaluator hard-fail + metadata | 90–150 |
| Builder script simplification/default path | 50–110 |
| CLI `--cache-dir` + metrics annotation | 40–80 |
| Tests | 160–260 |
| **Total** | **500–870 gross changed lines** |

This exceeds the 400-line review budget risk, but the user explicitly requested keeping backend/CLI/cache work in one Slice A and not splitting A1/A2. The safest way to keep review load manageable is to avoid API/UI/docs in this slice and prefer small refactors over deletion/rewrite.

If implementation proves unsafe due to size or entangled test fixtures, pause before apply and ask the parent/user for a delivery decision rather than silently splitting.

---

## 15. Open Implementation Notes for Apply Phase

- Prefer named exceptions such as `CacheContractError`, `CacheMissError`, `CacheStaleError`, and `CacheInvalidSnapshotError` to make CLI handling precise.
- Keep `NautilusCacheStorage` compatibility only if needed; otherwise tests should import canonical `CacheStorage` directly.
- Do not let `CacheStorage.exists()` treat legacy simple filenames as valid Nautilus-native cache in the default Nautilus directory.
- Make cache metadata deterministic. Avoid wall-clock build timestamps inside payloads unless placed under explicit telemetry excluded from determinism tests.
- If `--execution-mode nautilus_trade_fill` is requested with `--use-nautilus-cache`, fail clearly for Slice A unless native cache semantics are deliberately designed later.

---

## 16. Final Validation Reminder

A successful `--use-nautilus-cache` run is a screening result only:

```text
cache_source=nautilus_native
result_class=SCREENING
fresh Nautilus replay required before final validation
```

No cache artifact can promote a strategy to validation-grade edge by itself.
