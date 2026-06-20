# Tasks: nautilus-cache-hash-wallclock-fidelity

## Tier 1: Extend Code Hash Named-File List

### T1.1: Add base_accumulator_actor.py to code_hash
- [x] Modify `backend_nautilus/backtest/cache.py:_compute_hash_for_backend_nautilus()` to include `indicators/base_accumulator_actor.py`
- [x] Update docstring to explain why base_accumulator_actor is critical (base of 15/19 actors)

### T1.2: Add data and cache_build_core.py files to code_hash
- [x] Extend named-file list with `data/{klines.py, klines_1d.py, oi_lookup.py}` (warmup seed data)
- [x] Add `backtest/cache_build_core.py` (replay logic)
- [x] Verify hash remains deterministic (rglob sorted + named files appended in fixed order)
- [x] Create `backend_nautilus/tests/test_code_hash_coverage.py` with 8 tests confirming all files hashed
- [x] All 8 tests GREEN

## Tier 2a: Remove Wall-Clock Fallbacks and Fail-Loud

### T2a.0: Create MissingSimTimeError
- [x] Create `backend_nautilus/indicators/errors.py` with `class MissingSimTimeError(ValueError)`
- [x] Ensure subclass is documented and used consistently across all 9 calculators

### T2a.1: Fix vwap.py
- [x] Remove wall-clock fallback from `update_trade()`
- [x] Remove fallback from `get_indicators()`
- [x] Raise `MissingSimTimeError` when sim-time is None or ≤0
- [x] Verify actor injection in `vwap_actor.py:151,158,161` supplies tick.ts_event
- [x] Create test in `test_missing_sim_time_fail_loud.py` for vwap — PASS

### T2a.2: Fix vwap_multiperiod.py
- [x] Fix `update_with_trade()` and `get_indicators()` ONLY (actor-injected paths)
- [x] Leave `initialize()` and `update_daily()` REST helpers untouched (live-only)
- [x] Raise `MissingSimTimeError` when actor-injected sim-time is None or ≤0
- [x] Test vwap_multiperiod in fail-loud suite — PASS

### T2a.3: Fix sweep.py
- [x] Remove wall-clock fallback from `snapshot_window()`
- [x] Remove fallback from `get_all_indicators()`
- [x] Raise `MissingSimTimeError` when sim-time is None or ≤0
- [x] Test sweep in fail-loud suite — PASS

### T2a.4: Fix aggressive.py
- [x] Remove fallbacks from all 4 call sites: `snapshot_rolling_window()`, `detect_burst()`, `_get_rolling_raw()`, `get_percentile_stats()`
- [x] Raise `MissingSimTimeError` when sim-time is None or ≤0
- [x] Test aggressive in fail-loud suite — PASS

### T2a.5: Fix trapped.py
- [x] Remove wall-clock fallback from `snapshot_window()`
- [x] Raise `MissingSimTimeError` when sim-time is None or ≤0
- [x] Test trapped in fail-loud suite — PASS

### T2a.6: Fix volume_profile.py (2 critical sites)
- [x] Fix `get_nearest()` and `_calc_age_days()`
- [x] Place `MissingSimTimeError` raise BEFORE existing `except (ValueError, TypeError)` block (critical: avoid silent swallowing)
- [x] Verify volume_profile publishes only after `update_trade()` sets _current_ts_ms
- [x] Test volume_profile in fail-loud suite — PASS

### T2a.7: Fix footprint.py (NakedVPOCTracker)
- [x] Fix `NakedVPOCTracker.check_price()`
- [x] Raise `MissingSimTimeError` when sim-time is None or ≤0
- [x] Test footprint in fail-loud suite (avoid shadow-import collision with volume_profile.NakedVPOCTracker) — PASS

### T2a.8: Fix price_levels.py (seed-path invariant distinction)
- [x] Fix `initialize_from_klines()` (seed-path): raise when klines_1d data is malformed
- [x] Fix `update()` (actor-injection invariant): raise when ts_ms is None or ≤0 from actor
- [x] Document two distinct invariants inline (klines_1d always emits positive ts, actor always injects ts_ms>0)
- [x] Test price_levels in fail-loud suite — PASS

### T2a.9: Fix market_mode.py
- [x] Raise `MissingSimTimeError` when `now_ms is None` (not on falsy `0.0`)
- [x] Verify signal path (yaml_signal_strategy.py→context_evaluator.py) always injects real now_ms from bar.ts_event
- [x] Verify cache path (nautilus_cache_evaluator.py:228) legitimately passes explicit `0.0` at bootstrap (falsy but not None)
- [x] Test market_mode in fail-loud suite — PASS

### T2a.10: Shrink AST scanner allowlist
- [x] Update `backend_nautilus/tests/test_no_wall_clock_backtest_paths.py:ALLOWLIST` (remove 8 now-fixed files)
- [x] Keep 3 entries: `vwap_multiperiod.py` (REST init helpers), `nautilus_cache.py` (data path), `report.py`
- [x] Update `test_ast_scan_covers_signal_paths()` assertion: confirm market_mode.py NOT in ALLOWLIST
- [x] Run AST scanner tests — PASS

### T2a.11: Create fail-loud test suite
- [x] Create `backend_nautilus/tests/test_missing_sim_time_fail_loud.py` (18 tests)
- [x] Test each of 9 calculators + market_mode for explicit raise on missing/invalid sim-time
- [x] Force mode transitions in market_mode tests to exercise the updated code path
- [x] All 18 tests GREEN

## Tier 2b: Extend Canonical Plan Guard to Shared Builder

### T2b.1: Add cache_build kwarg to build_raw_actors_and_strategy
- [x] Add `cache_build: bool = False` parameter to `backend_nautilus/backtest/engine_runner.py:build_raw_actors_and_strategy()`
- [x] Modify function to call `assert_full_canonical_plan(actor_plan)` only when `cache_build=True`
- [x] Update docstring to explain parameter and guard behavior

### T2b.2: Pass cache_build=True from cache builders
- [x] Update `scripts/build_cache_nautilus.py:284-289` to pass `cache_build=True`
- [x] Update `backend_nautilus/backtest/nautilus_cache.py:365-375` to pass `cache_build=True`
- [x] Verify run_backtest_nautilus.py and run_live_nautilus.py use default `cache_build=False` (legitimate reduced plans)

### T2b.3: Add test coverage for cache_build guard
- [x] Create `backend_nautilus/tests/test_builder_seam_cache_build_guard.py`
- [x] Test that assert_full_canonical_plan is called when cache_build=True
- [x] Test that assert_full_canonical_plan is skipped when cache_build=False
- [x] 6 tests GREEN

### T2b.4: Integration check — verify all 5 callers
- [x] Audit all production call sites:
  - `build_cache_nautilus.py:284` — cache_build=True
  - `nautilus_cache.py:365` — cache_build=True
  - `cache_verify.py:248` — cache_build=False (read-only comparison, correct)
  - `run_backtest_nautilus.py:1356` — cache_build=False (reduced plan, correct)
  - `run_live_nautilus.py:1451` — cache_build=False (live mode, correct)
- [x] Confirm only cache builders assert full plan; verify build_raw_actors_and_strategy seam has no gaps

## Final Integration

### T2: Update tasks.md with completion state
- [x] Mark all 17 tasks complete in openspec/changes/nautilus-cache-hash-wallclock-fidelity/tasks.md
- [x] Prepare for archive phase

## Summary

- **Tier 1**: 2 tasks, 8 tests green, code_hash completeness achieved
- **Tier 2a**: 11 tasks, 18 fail-loud tests green, wall-clock fallbacks eliminated
- **Tier 2b**: 4 tasks, 6 cache_build guard tests green, shared seam protected
- **Total**: 17 tasks, all complete ✓
- **Verification gates**: All green (fail-loud 18/18, AST shrink 2/2, monkeypatch 50k-tick, parity 59/59, determinism 3/3)
