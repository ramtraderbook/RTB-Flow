# Design: nautilus-cache-hash-wallclock-fidelity

## Overview

Close cache code_hash fidelity gap and add two structural fidelity guarantees protecting the inviolable backtest==live invariant.

## Decisions

### D1 (Tier 1): Extend code_hash named-file list

**Action**: Append 5 named files to `_compute_hash_for_backend_nautilus()` loop in `backend_nautilus/backtest/cache.py:170-178`:
- `indicators/base_accumulator_actor.py` (top-level, sibling of rglob'd subdirs, never hashed today)
- `data/klines.py`
- `data/klines_1d.py`
- `data/oi_lookup.py`
- `backtest/cache_build_core.py`

**Hash remains deterministic**: rglob sorted + named files appended in fixed order, no set iteration.

### D2 (Tier 2a): Convert wall-clock fallbacks to explicit fails

**Resolution of proposal Open Question**: REMOVE wall-clock fallback entirely; calculator RAISES on absent sim-time.

**Evidence**: Actors inject tick.ts_event in BOTH live and backtest (vwap_actor.py:151,158,161; same actors run live via run_live_nautilus.py:1442 live_mode=True). Fallback is dead in BOTH modes → no if-backtest branch needed (the cleanest solution the proposal hoped for).

**Implementation strategy**:
- Create new `MissingSimTimeError(ValueError)` in `backend_nautilus/indicators/errors.py`
- In all 9 calculators (vwap, vwap_multiperiod, sweep, aggressive, trapped, volume_profile, footprint, price_levels, market_mode), raise instead of silent fallback
- Special handling for vwap_multiperiod: only fix `update_with_trade()` and `get_indicators()`; leave `initialize()` and `update_daily()` REST init helpers untouched (live-only, never reached from actor)
- Shrink ALLOWLIST in test_no_wall_clock_backtest_paths.py; scanner forbids reintroduction
- Special handling for market_mode.py: raise ONLY on `now_ms is None`, never on falsy `0.0` (nautilus_cache_evaluator.py legitimately passes explicit `0.0` at bootstrap)

### D3 (Tier 2b): Extend canonical plan guard to shared builder

**Problem**: `build_raw_actors_and_strategy()` has 3 callers:
- cache builders (full plan, already assert pre-call)
- run_backtest_nautilus.py:1365 (passes REDUCED dependency plan legitimately)
- run_live_nautilus.py:1451 (passes None=full)

**Solution**: Cannot assert unconditionally. Add `cache_build: bool = False` kwarg to `build_raw_actors_and_strategy()` in `backend_nautilus/backtest/engine_runner.py:793`. Call `assert_full_canonical_plan(actor_plan)` only when `cache_build=True`. Only cache builders pass `cache_build=True`.

**Caller-supplied flag in IO/wiring layer**: This is allowed by CLAUDE.md (not if-backtest in indicator logic).

## Evidence

The hard gate test `test_wall_clock_monkeypatch_bounded_replay()` monkeypatches `time.time`, `time.monotonic`, and `datetime.now` to raise during 50k-tick replay and passes — proving wall-clock fallback is dead today. `tick.ts_event` is Nautilus event time (sim in backtest, exchange-event in live), NOT `datetime.now()` inside indicator logic — that's why removal preserves live.

## Files Affected

**Code**:
- `backend_nautilus/backtest/cache.py` — extend code_hash
- `backend_nautilus/backtest/engine_runner.py` — add cache_build kwarg
- `backend_nautilus/indicators/errors.py` (new) — MissingSimTimeError
- `backend_nautilus/indicators/general/{vwap.py, vwap_multiperiod.py, volume_profile.py, price_levels.py}`
- `backend_nautilus/indicators/orderflow/{sweep.py, aggressive.py, trapped.py, footprint.py}`
- `backend_nautilus/signals/market_mode.py`
- `backend_nautilus/backtest/cache_build_core.py` (Tier 1)
- `scripts/build_cache_nautilus.py` — pass cache_build=True
- `backend_nautilus/backtest/nautilus_cache.py` — pass cache_build=True

**Tests** (new):
- `backend_nautilus/tests/test_code_hash_coverage.py` (Tier 1)
- `backend_nautilus/tests/test_missing_sim_time_fail_loud.py` (18 tests, all 9 calculators + market_mode)
- `backend_nautilus/tests/test_builder_seam_cache_build_guard.py` (6 tests, Tier 2b)

**Tests** (updated):
- `backend_nautilus/tests/test_no_wall_clock_backtest_paths.py` — shrink allowlist from 11 to 3 entries

## Verification Gates

- 18/18 fail-loud raise tests (Tier 2a)
- AST scanner with shrunk allowlist (2 tests)
- 50k-tick bounded replay monkeypatch test
- 59/59 parity tests across all 9 calculators + signal parity
- 3/3 determinism tests
