# Tasks: profile-nautilus-tick-dispatch-performance

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | ~140–180 |
| 400-line budget risk | Low |
| Chained PRs recommended | No |
| Suggested split | Single PR, self-contained |
| Delivery strategy | ask-on-risk |
| Chain strategy | not-applicable |

Decision needed before apply: No
Chained PRs recommended: No
Chain strategy: not-applicable
400-line budget risk: Low

### Rationale

Primary slice: one file (`volume_profile.py`) + one test file (`test_volume_profile_parity.py`). Pure additive — new fields, new method, defensive copies. No cross-file integration changes, no migrations, no deletion. `set_multi()` and `BarStats.to_dict()` are explicitly deferred to a follow-up slice. Well under the 400-line budget with comfortable margin.

---

## Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | VP memoization + parity tests | PR 1 | Single self-contained PR; no dependencies |

---

## Phase 1: Core Implementation — `_VPCalculator` dirty-cache memoization — Reverted

- [x] 1.1 Implemented `_VPCalculator` dirty-cache memoization prototype with invalidation on `add_trade`, `seed_from_klines`, and `on_bar_close`.
- [x] 1.2 Verified correctness with memoization parity/invalidation tests and determinism smoke.
- [x] 1.3 Reverted prototype after canonical 50k Nautilus smoke regressed from ~7.76s to ~9.317s. Defensive copies + dirty checks cost more than recompute in the full pipeline.

## Phase 2: Testing — Parity and Determinism

- [x] 2.1 In `backend_nautilus/tests/test_volume_profile_parity.py`, add `test_vp_memo_cache_parity()`: synthetic trades, call `compute(False)` twice without mutation → second result equals first (bit-exact scalars). Force recompute via `calc._profile_dirty = True; calc._cached_scalar = None` → compare output again. Covers SCEN-VP-memo-1 and SCEN-VP-memo-2.
- [x] 2.2 Add `test_vp_memo_invalidation_on_add_trade()`: after `add_trade()`, `compute(False)` result differs from cached pre-trade result. Covers SCEN-VP-memo-3.
- [x] 2.3 Add `test_vp_memo_invalidation_on_seed_from_klines()`: after `seed_from_klines(klines)`, cache invalidated, next `compute()` reflects seeded data. Covers SCEN-VP-memo-5.
- [x] 2.4 Add `test_vp_memo_invalidation_on_bar_close()`: after `on_bar_close()`, cache cleared, `compute()` returns fresh result for new bar. Covers SCEN-VP-memo-4.
- [x] 2.5 Run `pytest backend_nautilus/tests/test_volume_profile_parity.py` — all tests passed with prototype.
- [x] 2.6 Run `pytest backend_nautilus/tests/test_backtest_determinism.py` — smoke x3 passed with prototype.

## Phase 3: Performance Verification

- [x] 3.1 Run canonical 50k Nautilus smoke twice. Result: 9.333s and 9.301s (avg 9.317s), a ~20% regression vs ~7.76s Phase 6 baseline. Decision: revert.

## Phase 4: Documentation

- [x] 4.1 Documented outcome in this task file instead of keeping code docstring, because the prototype was reverted.

## Outcome

Do not keep `_VPCalculator.compute()` memoization in this form. It is correct but slower in the canonical Nautilus pipeline. Future VP optimization should first measure compute call count, mutation frequency, and cache-hit ratio in pipeline context before adding defensive caching overhead.
