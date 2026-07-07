# Tasks: Throttle Nautilus Registry Publications

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | ~280–340 |
| 400-line budget risk | Low |
| Chained PRs recommended | No |
| Suggested split | Single PR |
| Delivery strategy | ask-on-risk |
| Chain strategy | pending |

Decision needed before apply: No
Chained PRs recommended: No
Chain strategy: pending
400-line budget risk: Low

### Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | Throttle infrastructure in both actors + engine_runner wiring + new parity test | PR 1 | 5 files; includes all existing parity test adaptations |

## Phase 1: Infrastructure (both actors)

- [ ] 1.1 In `backend_nautilus/indicators/general/ohlcv_actor.py`: add `throttle_registry_writes: bool = True` constructor param, `_registry_seeded: bool = False`, `_last_result: dict | None = None` fields
- [ ] 1.2 In `OHLCVActor`: add `_publish_registry_values(result, *, force=False, closed_tf=None) -> None` helper that calls `RegistryAdapter.set()` for all keys in result
- [ ] 1.3 In `OHLCVActor.on_trade_tick`: throttle registry writes — update calculator + cache `_last_result` every tick; publish via `_publish_registry_values` only on first tick (seed) or when `_throttle_registry_writes=False`
- [ ] 1.4 In `OHLCVActor.on_bar`: call `_publish_registry_values(force=True)` to force-flush all OHLCV keys at bar boundary (cross-TF aggregate + `ohlcv_close`); keep OHLCVSnapshot publishing unchanged
- [ ] 1.5 Add `force_flush_registry() -> None` public method to `OHLCVActor` for explicit flush by engine_runner finalization
- [ ] 1.6 In `backend_nautilus/indicators/general/bar_stats_actor.py`: add identical throttle infrastructure — constructor param, seed flag, `_last_result` cache, `_publish_registry_values` helper
- [ ] 1.7 In `BarStatsActor.on_trade_tick`: throttle registry writes — update calculator + cache `_last_result` every tick; publish via `_publish_registry_values` only on first tick or when `_throttle_registry_writes=False`
- [ ] 1.8 In `BarStatsActor.on_bar`: currently a no-op; change to call `_publish_registry_values(force=True)` to force-flush all 46 BarStats keys at every TF boundary + `bar_stats_4h_history`
- [ ] 1.9 Add `force_flush_registry() -> None` public method to `BarStatsActor`

## Phase 2: Engine Runner Wiring

- [ ] 2.1 In `backend_nautilus/backtest/engine_runner.py`: update `build_registry_and_actors()` — pass `throttle_registry_writes=True` to `OHLCVActor(..., throttle_registry_writes=True)` and `BarStatsActor(..., throttle_registry_writes=True)` (production default, explicit)
- [ ] 2.2 In `build_raw_actors_and_strategy()`: pass same `throttle_registry_writes=True` to both actor constructors
- [ ] 2.3 In `run_replay_loop()`: after `strategy.on_stop()`, call `force_flush_registry()` on both `ohlcv_actor` and `bar_stats_actor` if the method exists (check `hasattr` for forward compat)

## Phase 3: Existing Parity Test Adaptations

- [ ] 3.1 In `backend_nautilus/tests/test_ohlcv_parity.py`: update `_make_actor()` to pass `throttle_registry_writes=False` — existing byte-exact tests require per-tick publication
- [ ] 3.2 In `backend_nautilus/tests/test_bar_stats_parity.py`: update `_make_actor()` to pass `throttle_registry_writes=False` — existing byte-exact tests require per-tick publication

## Phase 4: New Throttle Parity Test

- [ ] 4.1 Create `backend_nautilus/tests/test_throttle_parity.py` with `test_throttled_vs_unthrottled_identical_signals_and_trades`: run same bounded backtest (50k ticks, 2026-03-10) twice — once with actors throttled, once unthrottled — assert identical `signals[]`, `trade_history`, and all `_deterministic_keys` metrics
- [ ] 4.2 Add `test_bar_boundary_snapshot_parity`: feed synthetic tick sequence that crosses 5m + 4h boundaries; compare registry keys at each boundary between throttled and unthrottled actors — all consumed keys must be byte-exact
- [ ] 4.3 Add `test_first_tick_force_publish`: verify that throttled actor publishes all keys on very first `on_trade_tick` call (seed guarantee)

## Phase 5: Determinism Smoke

- [ ] 5.1 Existing `test_backtest_determinism.py::TestBacktestDeterminism::test_smoke_determinism_x3` already runs with production (throttled) actors via `run_backtest_nautilus.py` — verify it passes as-is (no change needed; throttling is the production default)

## Phase 6: Documentation

- [ ] 6.1 Add throttle contract docstring note to both actors: "Throttling MAY make registry values stale mid-bar; production consumers MUST read these actors' flat keys only after actor bar flush events."

## Implementation Order

1. **Phase 1 (Infrastructure)** — both actors are independent; implement OHLCVActor first (simpler, has `ohlcv_close` explicit path), then mirror in BarStatsActor
2. **Phase 2 (Engine Runner)** — wire production defaults after Phase 1 is done
3. **Phase 3 (Parity Test Adaptations)** — opt-out existing byte-exact tests to unthrottled mode so they pass unchanged
4. **Phase 4 (New Parity Test)** — validates the new behavior
5. **Phase 5 (Determinism Smoke)** — verify `test_smoke_determinism_x3` passes with throttled production defaults
6. **Phase 6 (Docs)** — docstrings only; no other doc files need changes per proposal scope

## Verification Gates

- `pytest backend_nautilus/tests/test_ohlcv_parity.py` — passes with `throttle_registry_writes=False`
- `pytest backend_nautilus/tests/test_bar_stats_parity.py` — passes with `throttle_registry_writes=False`
- `pytest backend_nautilus/tests/test_throttle_parity.py` — new throttled-vs-unthrottled parity tests pass
- `pytest backend_nautilus/tests/test_backtest_determinism.py::TestBacktestDeterminism::test_smoke_determinism_x3` — passes with throttled production defaults (no param change needed)

## Attempt Outcome — Reverted

- [x] Implemented prototype after the initial writer timed out.
- [x] Fixed `ohlcv_close` timing regression so `test_ohlcv_publication_timing.py` passed (`4 passed`).
- [x] Fixed new throttle unit tests so non-integration cases passed (`7 passed, 1 deselected`).
- [x] Verified smoke determinism still passed (`3 passed, 5 deselected`).
- [x] Verified throttled-vs-unthrottled integration parity passed (`1 passed`).
- [x] Measured canonical 50k performance smoke twice: `10.57s`, `10.19s`, which is a regression vs the ~`7.76s` Phase 6 baseline.
- [x] Reverted production code/test prototype because correctness without performance improvement does not justify touching registry publication timing.

### Decision

Do not keep registry publication throttling in this form. It is possible to make it correct, but it is slower in the canonical pipeline. Future work should instrument why skipping writes does not reduce wall time before reattempting this optimization.
