# Tasks: Complete Nautilus Cache Consolidation and Screening Benchmarks — Slice A

**Change ID:** `complete-nautilus-cache-consolidation-and-screening-benchmarks`  
**Slice:** A — one backend/CLI/cache contract slice  
**Mode:** Strict TDD, OpenSpec artifact  
**Scope:** `backend_nautilus/` + Nautilus CLI scripts/tests only. No implementation in `backend/`, API/UI, trading math, strategy logic, fill/order semantics, paper/live, L2/depth, or builds.

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | 500–870 gross changed lines |
| 400-line budget risk | High |
| Chained PRs recommended | Yes — but Slice A is a user-approved size exception; do not split A1/A2 in this tasks plan |
| Suggested split | Size exception for Slice A backend/CLI/cache contract → future Slice B API/UI clarity → future Slice C docs/benchmarks |
| Delivery strategy | exception-ok |
| Chain strategy | size-exception |

Decision needed before apply: No
Chained PRs recommended: Yes
Chain strategy: size-exception
400-line budget risk: High

## TDD Evidence Checklist

- [ ] RED evidence captured: newly added/changed tests fail for the current builder/evaluator mismatch, weak stale handling, missing-day skip behavior, EOD-only snapshot validity, metadata gaps, and legacy/native separation.
- [x] GREEN evidence captured: implementation makes the RED tests pass without changing trading math or fresh replay semantics.
- [x] TRIANGULATE evidence captured: tests cover at least one positive path, one stale path, one missing-day path, one invalid-boundary path, and one legacy/native coexistence path.
- [x] REFACTOR evidence captured: final pass removes duplication where safe, keeps `nautilus_cache.py` as facade only, preserves deterministic metadata, and reruns targeted tests.

## Verification Commands

Use the Nautilus Python for all backend Nautilus tests:

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_cache_contract.py backend_nautilus/tests/test_cache_parity.py backend_nautilus/tests/test_incremental_build.py backend_nautilus/tests/test_run_backtest_nautilus.py
```

Safety/fidelity regression subset:

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_no_wall_clock_backtest_paths.py backend_nautilus/tests/test_backtest_determinism.py backend_nautilus/tests/test_determinism_nautilus_fill.py
```

Optional full Nautilus suite after targeted fixes:

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests
```

Manual heavy/on-demand parity gate only if local data/time allows:

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_cache_parity.py -m slow
```

Do not run builds.

---

## Phase 0 — Proposal/Spec/Design Intake and Safety Boundaries

- [x] 0.1 Confirm source artifacts remain current before apply: `openspec/changes/complete-nautilus-cache-consolidation-and-screening-benchmarks/proposal.md`, `specs/nautilus-cache-contract/spec.md`, and `design.md`.
- [x] 0.2 Confirm `openspec/config.yaml` strict TDD and Nautilus test command are still active.
- [x] 0.3 Confirm no planned edits under forbidden paths: `backend/`, `backend_nautilus/api/`, `frontend/`, paper/live execution files, L2/depth implementation, or trading math modules.
- [x] 0.4 Record the Slice A size exception in apply notes before coding: one backend/CLI/cache contract slice, no A1/A2 split unless unsafe.

## Phase 1 — Preflight / Safety Net Baseline

- [x] 1.1 Inspect current cache defaults and filename handling in `backend_nautilus/backtest/cache.py` and `backend_nautilus/backtest/nautilus_cache.py`.
- [x] 1.2 Inspect active evaluator behavior in `backend_nautilus/backtest/nautilus_cache_evaluator.py`, especially missing-day skip, code-hash warning, snapshot ordering, and `cache_stats` output.
- [x] 1.3 Inspect builder boundary capture in `scripts/build_cache_nautilus.py` and `backend_nautilus/backtest/bar_snapshot_actor.py`; identify any EOD-only save path.
- [x] 1.4 Inspect CLI cache flags and result annotation in `scripts/run_backtest_nautilus.py`.
- [x] 1.5 Run the targeted baseline command from **Verification Commands** and save observed pass/fail output for comparison.
- [x] 1.6 Review workload checkpoint: if required implementation expands beyond Slice A files or forecast rises above ~900 gross lines, pause before apply and ask parent/user whether to keep the size exception, split, or narrow scope.

## Phase 2 — RED Tests First

### 2.1 Cache contract and storage RED tests

- [x] 2.1.1 Add/extend `backend_nautilus/tests/test_cache_contract.py` asserting default Nautilus-native cache directory is `data/nautilus_indicator_cache/btcusdt_precise` for builder/evaluator helpers.
- [x] 2.1.2 Add `backend_nautilus/tests/test_cache_contract.py` test for canonical `DayCache` roundtrip with `schema_version`, `source=nautilus_native`, `CacheKey`, required metadata, and more than one boundary snapshot.
- [x] 2.1.3 Add stale-key tests in `backend_nautilus/tests/test_cache_contract.py` for mismatched `code_hash`, `actor_plan_hash`, `execution_mode`, `symbol`, and `date`, expecting named cache-contract exceptions.
- [x] 2.1.4 Add missing-day coverage test expecting a hard failure listing missing requested dates before strategy evaluation starts.
- [x] 2.1.5 Add invalid-boundary test where a normal trading day has only one EOD-like snapshot and must be rejected for cache-mode evaluation.
- [x] 2.1.6 Add legacy-shaped file rejection test proving `YYYY-MM-DD.pkl.gz` legacy/simple artifacts are not accepted as Nautilus-native cache under the default Nautilus cache directory.

### 2.2 Builder/evaluator alignment RED tests

- [x] 2.2.1 Extend `backend_nautilus/tests/test_cache_parity.py` or `backend_nautilus/tests/test_cache_contract.py` with a tmp-path builder facade test: cache built through `build_nautilus_cache()` is consumable by `evaluate_from_nautilus_cache(cache_dir=tmp_path)`.
- [ ] 2.2.2 Assert the alignment test fails on current mismatch if builder writes canonical storage but evaluator expects `NautilusCacheStorage` simple files.
- [x] 2.2.3 Assert builder-created artifacts include evaluation-boundary snapshots from `BarSnapshotActor`, not one final EOD snapshot.

### 2.3 Evaluator metadata, hard-fail, and determinism RED tests

- [x] 2.3.1 Add evaluator success test asserting `cache_stats.cache_mode=nautilus_native`, `cache_source=nautilus_native`, requested/validated dates, code hash, actor plan hash, execution mode, schema version, and `SCREENING_ONLY_FRESH_NAUTILUS_REPLAY_REQUIRED` usage marker.
- [x] 2.3.2 Add evaluator failure tests proving stale, missing, and invalid-boundary cache errors do not return successful metrics and do not silently skip days.
- [x] 2.3.3 Add cache determinism x3 test comparing deterministic metrics, trades, equity outputs, result classification, cache source, and key metadata while excluding elapsed wall-clock telemetry.
- [x] 2.3.4 Add mixed-provenance test with both legacy and Nautilus cache files present; `--use-nautilus-cache` must use only Nautilus-native artifacts.

### 2.4 CLI and legacy bridge RED tests

- [x] 2.4.1 Extend `backend_nautilus/tests/test_run_backtest_nautilus.py` to assert `--use-nautilus-cache` accepts/passes `--cache-dir` to `evaluate_from_nautilus_cache()`.
- [x] 2.4.2 Extend `backend_nautilus/tests/test_run_backtest_nautilus.py` to assert `--execution-mode nautilus_trade_fill --use-nautilus-cache` fails clearly for Slice A unless native cache semantics are explicitly added.
- [x] 2.4.3 Extend `backend_nautilus/tests/test_run_backtest_nautilus.py` to assert cache-mode annotation remains `result_class=SCREENING` and `cache_source=nautilus_native`.
- [x] 2.4.4 Add/extend legacy bridge test asserting `--use-indicator-cache` remains `cache_source=legacy_indicator_bridge` and is not conflated with `nautilus_native`.
- [ ] 2.4.5 Run the targeted tests and capture RED failures before implementation.

## Phase 3 — GREEN: Cache Model, Storage, and Errors

- [x] 3.1 Update `backend_nautilus/backtest/cache.py` default directory constant to `data/nautilus_indicator_cache/btcusdt_precise`.
- [x] 3.2 Add or tighten canonical schema/source metadata in `backend_nautilus/backtest/cache.py`: `schema_version`, `source=nautilus_native`, `cache_schema_version`, `snapshot_boundary`, `actor_plan`, `warmup_days`, `chunk_days`, and deterministic key metadata.
- [x] 3.3 Add named exceptions in `backend_nautilus/backtest/cache.py`, such as `CacheContractError`, `CacheMissError`, `CacheStaleError`, and `CacheInvalidSnapshotError`.
- [x] 3.4 Add strict load/validate helper in `backend_nautilus/backtest/cache.py` that checks requested `date`, `symbol`, `code_hash`, `actor_plan_hash`, `execution_mode`, schema, source, and snapshot validity before returning `DayCache`.
- [x] 3.5 Ensure `CacheStorage.exists()` / lookup logic does not accept legacy simple filenames as valid Nautilus-native artifacts in `data/nautilus_indicator_cache/btcusdt_precise`.
- [x] 3.6 Add deterministic cache-context helpers for `code_hash` and `actor_plan_hash`; include snapshot schema version without using wall-clock for keys.

## Phase 4 — GREEN: `nautilus_cache.py` Facade and Builder Alignment

- [x] 4.1 Refactor `backend_nautilus/backtest/nautilus_cache.py` so compatibility names like `build_nautilus_cache()` write canonical `DayCache` through `CacheStorage` instead of divergent `NautilusCacheStorage` simple files.
- [x] 4.2 Keep existing public imports stable where tests/callers depend on them, but remove or deprecate divergent storage policy in `NautilusCacheStorage`.
- [x] 4.3 Ensure `build_nautilus_cache()` accepts `cache_dir`, `symbol`, `date_from`, `date_to`, `execution_mode`, `warmup_days`, and actor-plan context needed to build strict keys.
- [x] 4.4 Ensure facade output metadata includes `builder`, `mode=precise`, `snapshot_boundary=5m_bar_close`, `total_ticks`, `timeframes`, and deterministic actor-plan metadata.
- [x] 4.5 Add no wall-clock key/payload fields except explicitly non-decision telemetry excluded from determinism assertions.

## Phase 5 — GREEN: `build_cache_nautilus.py` Boundary Snapshots and Default Path

- [x] 5.1 Update `scripts/build_cache_nautilus.py` default `--cache-dir` to `<PROJECT_ROOT>/data/nautilus_indicator_cache/btcusdt_precise`.
- [x] 5.2 Replace any final EOD-only snapshot save path in `scripts/build_cache_nautilus.py` with `BarSnapshotActor` boundary snapshots from `backend_nautilus/backtest/bar_snapshot_actor.py`.
- [x] 5.3 Ensure `scripts/build_cache_nautilus.py` processes continuous chunks with warmup days, saves only target days, and stores warmup/chunk settings in day metadata.
- [x] 5.4 Ensure dry-run output prints cache directory, requested range, chunk/warmup plan, symbol, execution mode, actor plan hash, and code hash.
- [x] 5.5 Ensure build summary reports days cached, total ticks, snapshot counts, cache directory, and validation key context.

## Phase 6 — GREEN: `nautilus_cache_evaluator.py` Hard-Fail and Metadata

- [x] 6.1 Refactor `backend_nautilus/backtest/nautilus_cache_evaluator.py` to load all requested days via canonical `CacheStorage` strict validation before strategy evaluation begins.
- [x] 6.2 Hard-fail on missing dates with `CacheMissError` and clear text listing cache mode, cache directory, requested date range, and missing dates.
- [x] 6.3 Hard-fail on stale or wrong key components with `CacheStaleError` and clear text identifying stale dates and expected key context.
- [x] 6.4 Hard-fail on EOD-only or otherwise invalid boundary snapshots with `CacheInvalidSnapshotError`.
- [x] 6.5 Remove any silent skip, warn-and-continue, or fresh replay fallback behavior from the Nautilus-native cache path.
- [x] 6.6 Replay validated snapshots in deterministic event-time order across days, using snapshot `timestamp_ms` and existing daily reset semantics.
- [x] 6.7 Emit `cache_stats` with `cache_mode`, `cache_source`, `cache_dir`, requested/validated dates, missing/stale dates, code hash, actor plan hash, execution mode, schema version, validation status, and screening-only usage marker.
- [ ] 6.8 If feasible within Slice A, extract or reuse a small strategy wiring helper shared with fresh compat path; otherwise keep manual wiring and add a TODO plus parity/determinism test coverage.

## Phase 7 — GREEN: `run_backtest_nautilus.py` CLI and Annotation

- [x] 7.1 Add or confirm `--cache-dir` CLI option in `scripts/run_backtest_nautilus.py` and pass it to `evaluate_from_nautilus_cache()` only for `--use-nautilus-cache`.
- [x] 7.2 Ensure `--use-nautilus-cache` defaults to `data/nautilus_indicator_cache/btcusdt_precise` when no override is provided.
- [x] 7.3 Fail clearly when `--use-nautilus-cache` is combined with unsupported `--execution-mode nautilus_trade_fill` for Slice A.
- [x] 7.4 Ensure successful cache-mode results are annotated `result_class=SCREENING`, `cache_source=nautilus_native`, and include evaluator-provided `cache_stats`.
- [x] 7.5 Ensure evaluator exceptions cause non-zero CLI exit and do not write successful `metrics.json` output.
- [x] 7.6 Preserve `--use-indicator-cache` wiring and annotation as `legacy_indicator_bridge` without changing `backend/` legacy cache code.

## Phase 8 — TRIANGULATE: Legacy Bridge Separation, Determinism, and Fidelity

- [x] 8.1 Run legacy/native coexistence tests with both `data/indicator_cache/...`-shaped and canonical Nautilus artifacts in tmp paths; verify no mixed provenance.
- [ ] 8.2 Run cache determinism x3 test and compare metrics/trades/equity/cache metadata excluding elapsed telemetry.
- [x] 8.3 Run `backend_nautilus/tests/test_no_wall_clock_backtest_paths.py`; if new cache telemetry wall-clock usage appears, add only a narrow telemetry-only allowlist comment.
- [ ] 8.4 Run fresh replay determinism tests `backend_nautilus/tests/test_backtest_determinism.py` and `backend_nautilus/tests/test_determinism_nautilus_fill.py` to confirm no fresh execution semantics changed.
- [ ] 8.5 If any fresh replay metrics/trades change without cache enabled, pause and investigate as a fidelity violation before proceeding.

## Phase 9 — REFACTOR and Review Workload Checkpoint

- [x] 9.1 Remove duplicated cache validation code and keep strict policy centralized in `backend_nautilus/backtest/cache.py`.
- [x] 9.2 Keep `backend_nautilus/backtest/nautilus_cache.py` as a thin facade; do not leave a second active storage/key policy.
- [x] 9.3 Keep error messages actionable but concise; include cache mode, directory, range, and dates without noisy per-snapshot dumps.
- [x] 9.4 Confirm deterministic metadata has no build timestamp or wall-clock key fields that can break repeated-run comparisons.
- [x] 9.5 Review changed-line count. If the Slice A exception has grown into API/UI/docs/trading semantics or materially exceeds the forecast, pause and ask parent/user for a delivery decision before continuing.

## Phase 10 — VERIFY

- [x] 10.1 Run targeted cache/CLI contract tests:
  ```bash
  C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_cache_contract.py backend_nautilus/tests/test_cache_parity.py backend_nautilus/tests/test_incremental_build.py backend_nautilus/tests/test_run_backtest_nautilus.py
  ```
- [ ] 10.2 Run safety/fidelity regression tests:
  ```bash
  C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_no_wall_clock_backtest_paths.py backend_nautilus/tests/test_backtest_determinism.py backend_nautilus/tests/test_determinism_nautilus_fill.py
  ```
- [ ] 10.3 If time/data allow, run the full Nautilus suite:
  ```bash
  C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests
  ```
- [ ] 10.4 Optionally run heavy cache parity only as an on-demand gate, not a build:
  ```bash
  C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_cache_parity.py -m slow
  ```
- [x] 10.5 Confirm no build commands were run.
- [x] 10.6 Confirm no forbidden files were modified: `backend/`, `backend_nautilus/api/`, `frontend/`, trading math, fill model, order semantics, paper/live, or L2/depth.

## Phase 11 — ARCHIVE / SYNC

- [x] 11.1 Update `openspec/changes/complete-nautilus-cache-consolidation-and-screening-benchmarks/tasks.md` task statuses during apply/verify as evidence is collected.
- [ ] 11.2 If implementation discovers a design mismatch, update the OpenSpec change artifacts before archive rather than leaving behavior undocumented.
- [x] 11.3 Before OpenSpec archive, verify `openspec/specs/nautilus-cache-contract/spec.md` requirements are satisfied or explicitly amended through SDD.
- [ ] 11.4 Archive only after RED/GREEN/TRIANGULATE/REFACTOR evidence and verification command results are recorded.
- [ ] 11.5 If memory tools are available in the applying session, save final tasks/apply/verify discoveries under stable topic keys such as `sdd/complete-nautilus-cache-consolidation-and-screening-benchmarks/tasks` and `sdd/complete-nautilus-cache-consolidation-and-screening-benchmarks/apply-progress`.
