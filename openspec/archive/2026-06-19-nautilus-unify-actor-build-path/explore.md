# Exploration: nautilus-unify-actor-build-path

> Persisted also in engram: topic `sdd/nautilus-unify-actor-build-path/explore` (obs #1762).

## Key finding (honest)

**There is NO active drift today.** The 3 actor-build sites all instantiate the same 19 canonical actors in the same order. The single source of truth for actor order is `FULL_ACTOR_ORDER` in `backend_nautilus/backtest/actor_planner.py`. The *real* issue is a **test-coverage gap**, not a live bug.

## Actor-build site map

| Site | Function | File | Pruning | Kernel | Used by |
|------|----------|------|---------|--------|---------|
| 1 (test) | `build_registry_and_actors()` | `engine_runner.py:396` | No | TestClock stubs | tests / A-B harnesses |
| 2 (backtest+cache) | `build_raw_actors_and_strategy()` | `engine_runner.py:793` | Yes (actor_plan) | BacktestEngine | run_backtest_nautilus.py, build_cache_nautilus.py |
| 3 (live) | `_build_actors_and_strategy()` | `run_live_nautilus.py:1411` | No | TradingNode | run_live_nautilus.py |

## Drift analysis

- Sites 2 and 3 build the same 19 actors in the same order — byte-identical for actor-order purposes.
- ONE intentional, legitimate difference: `OITrackerActor` is seeded `date_from_ms=replay_start_ms` (Site 2) vs `date_from_ms=0` (Site 3, seeds all OI history for live warmup). Does NOT affect actor order, `engine_order_hash`, cache keys, or parity.
- **The real risk — test gap:** `test_actor_order_c1.py` has an S1 test enforcing Site 2's `actor_factories` matches `FULL_ACTOR_ORDER`, but **no equivalent S2 test for Site 3's `actors_list`**. Adding actor #20 to FULL_ACTOR_ORDER + Site 2 but forgetting Site 3 = silent live/backtest divergence with no CI gate.

## Approaches

| Approach | Pros | Cons | Effort | Live-code blast radius |
|----------|------|------|--------|------------------------|
| **A: Test-only parity gate** — assert Site 3 `actors_list` matches `FULL_ACTOR_ORDER` (mirror S1 for Site 3) | Zero live-code change; closes the actual risk at CI | Leaves structural duplication | Low (~30 lines, 1 test) | None |
| **B: Structural extraction** — `live_mode: bool=False` param on `build_raw_actors_and_strategy()`; `_build_actors_and_strategy()` becomes a thin wrapper | Removes duplication; single place for future actor additions | Touches LIVE TradingNode wiring | Medium (~80 lines, 2 files) | Low (additive param) |
| **C: Shared factory module** (cache_build_core analogy) | Cleanest DRY | Largest refactor; indirection | Med-High | Medium |

## Recommendation

**PR1 (test-only, zero risk)** closes the genuine gap: add `test_actors_list_subsequence_matches_full_actor_order` (S2 for Site 3). **PR2 (structural, optional)** only after PR1 green: add `live_mode` param, fold the live builder into `engine_runner`. Do NOT merge PR2 without PR1 green.

Because there is no active drift, PR1 captures ~all the real value. PR2 is DRY cleanup on live code.

## Fidelity / determinism risks

- `engine_order_hash` derives from `FULL_ACTOR_ORDER` (not from actor_factories directly) → unifying without changing FULL_ACTOR_ORDER = no cache invalidation.
- `actor_plan_hash` stays identical.
- OITrackerActor `date_from_ms` difference must be preserved EXPLICITLY in any unification (warmup-seed concern, not actor-order).
- Gates that must stay green: `test_actor_order_c1.py` (all + S1), `test_backtest_determinism.py`, `test_actor_planner_parity.py`, `test_signal_parity.py`, `test_parity_real_day.py`.

## Decision needed
Just the test gate (PR1) vs test gate + structural cleanup (PR1 + PR2 on live code). Both safe; the question is appetite for touching the live TradingNode path with no active drift to fix.
