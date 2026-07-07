# Tasks: OrderFlow AggTrade-Only Indicators

## Review Workload Forecast

| Field | Value |
|---|---|
| Estimated changed lines | > 1,200 |
| 400-line budget risk | High |
| Chained/auto-sliced PRs recommended | Yes |
| Strategy | Auto-slice by reviewable behavior |
| First apply slice | Slice 1 — VPIN base calculator + tests |

## Slice 0 — SDD Planning

- [x] 0.1 Create proposal for `orderflow-aggtrade-indicators`
- [x] 0.2 Create spec with locked formulas/key contracts
- [x] 0.3 Create design with actor/calculator architecture
- [x] 0.4 Create tasks with reviewable slices and tests

## Slice 1 — VPIN Base Calculator + Tests

Goal: deterministic VPIN core without actor wiring.

- [x] 1.1 RED: create `backend_nautilus/tests/test_aggtrade_extras_vpin.py` covering bucket formation, trade split across bucket boundary, cross-bar carryover, warmup None, exact N transition, percentile extended warmup, deterministic replay.
- [x] 1.2 GREEN: create `backend_nautilus/indicators/orderflow/aggtrade_extras.py` with VPIN calculator constants `VPIN_BUCKET_VOLUME = 50.0`, `VPIN_ROLLING_WINDOW = 50`, percentile warmup `100` buckets.
- [x] 1.3 GREEN: implement public VPIN snapshot keys: `vpin_value`, `vpin_bucket_count`, `vpin_current_bucket_fill`, `vpin_imbalance`, `vpin_percentile`.
- [x] 1.4 TRIANGULATE: add tests for multiple buckets closing inside one large trade and stable percentile ordering/ties.
- [x] 1.5 REFACTOR: keep implementation O(1) per trade except bucket-close bookkeeping; no wall-clock imports/calls.

Verification:

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_aggtrade_extras_vpin.py -q
```

## Slice 2 — VPIN Toxicity Gate

Goal: expose objective YAML-consumable toxicity state derived from VPIN percentile.

- [x] 2.1 RED: extend VPIN tests for `LOW`, `NORMAL`, `HIGH`, `EXTREME`, active threshold at percentile `>= 90`, and warmup None until 100 buckets.
- [x] 2.2 GREEN: implement `vpin_toxicity_active` and `vpin_toxicity_level` in the calculator snapshot.
- [x] 2.3 TRIANGULATE: test transition from `EXTREME` to `NORMAL` after balanced buckets enter history.
- [ ] 2.4 Add a focused trigger-evaluator/YAML condition test if existing evaluator coverage does not cover global boolean keys.

Verification:

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_aggtrade_extras_vpin.py -q
```

## Slice 3 — POI + Unfinished Auctions Calculator + Tests

Goal: deterministic trade-footprint per-TF state without actor wiring.

- [x] 3.1 RED: create `backend_nautilus/tests/test_aggtrade_extras_footprint.py` covering POI buy/sell zones, top-20 bounding, deterministic sorting, no-zones empty list after first close, warmup None before first close.
- [x] 3.2 RED: add Unfinished Auction tests for high two-sided, high clean exhaustion, low two-sided, both extremes, empty bar None.
- [x] 3.3 GREEN: implement own per-timeframe `$10` price-level accumulators in `aggtrade_extras.py`.
- [x] 3.4 GREEN: implement `close_period(timeframe)` publishing `poi_*_{tf}` and `unfinished_auction_*_{tf}` keys.
- [x] 3.5 TRIANGULATE: add tests for tie sorting and nearest buy/sell POI price selection relative to last trade price.
- [x] 3.6 REFACTOR: cap published zones and avoid copying full profiles on tick.

Verification:

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_aggtrade_extras_footprint.py -q
```

## Slice 4 — Nautilus Actor Seam

Goal: publish calculator output through a deterministic actor using sim-time only.

- [x] 4.1 RED: add actor tests to `test_aggtrade_extras_vpin.py` and/or `test_aggtrade_extras_footprint.py` using `TestClock`, `MessageBus`, `TestComponentStubs`, and `RegistryAdapter`.
- [x] 4.2 GREEN: create `backend_nautilus/indicators/orderflow/aggtrade_extras_actor.py` subscribing to `TradeTick` and all canonical bars.
- [x] 4.3 GREEN: publish VPIN keys when buckets close; publish POI/UA keys on bar close.
- [x] 4.4 TRIANGULATE: test multiple bucket closes in one tick and bar-close publication for `5m`.
- [x] 4.5 REFACTOR: ensure no time-based throttling; all cadence is bucket-close or bar-close.

Verification:

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_aggtrade_extras_vpin.py backend_nautilus/tests/test_aggtrade_extras_footprint.py -q
```

## Slice 5 — Builder, Planner, Coverage Wiring

Goal: make the actor available in replay, live, cache dependency planning, and coverage metadata.

- [x] 5.1 RED: update planner tests to expect 23 actors and prefix mappings for `vpin_`, `poi_`, `unfinished_auction_`.
- [x] 5.2 GREEN: modify `backend_nautilus/backtest/actor_planner.py` full order and `_actors_for_ref()`.
- [x] 5.3 GREEN: modify `backend_nautilus/backtest/engine_runner.py` in both builder paths.
- [x] 5.4 GREEN: update actor order tests if needed; actor must be before `YAMLSignalStrategy`.
- [x] 5.5 GREEN: update `backend_nautilus/backtest/coverage_matrix.py` and its tests.
- [x] 5.6 Verify intentional Nautilus cache invalidation from actor-order hash change is documented.

Verification:

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest \
  backend_nautilus/tests/test_actor_planner.py \
  backend_nautilus/tests/test_actor_order_c1.py \
  backend_nautilus/tests/test_coverage_matrix.py -q
```

## Slice 6 — Docs, Indicator Tiers, Catalog Decision

Goal: document contracts and expose indicators to generation only after catalog path is known.

- [x] 6.1 Update `docs/ORDERFLOW_COVERAGE_MATRIX.md` with `vpin_*`, `poi_*`, `unfinished_auction_*` rows.
- [x] 6.2 Update `docs/BACKTEST_INDICATOR_TIERS.md` with new Tier 1 aggTrades-only indicators.
- [x] 6.3 Update `manual/INDICATOR_MODULES_3X.md` with formulas, interpretation, limitations, and warning that POI/UA are trade-footprint, not DOM.
- [x] 6.4 Investigate `backend/llm/semantic_catalog.yaml` generation path before editing; if unresolved, document blocker instead of hand-editing generated blocks.
- [x] 6.5 Add or update doc validation tests.

Verification:

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest \
  backend_nautilus/tests/test_coverage_matrix_doc.py -q
```

## Slice 7 — Final Fidelity / Regression Verification

- [x] 7.1 Run new indicator test files.
- [x] 7.2 Run no-wall-clock and missing-sim-time gates.
- [x] 7.3 Run actor planner/order/coverage tests.
- [x] 7.4 Run adjacent OrderFlow parity tests.
- [x] 7.5 Run `lens_diagnostics mode=all` or equivalent final diagnostics for edited files.
- [x] 7.6 Save apply progress and key discoveries to Engram.

Verification:

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest \
  backend_nautilus/tests/test_aggtrade_extras_vpin.py \
  backend_nautilus/tests/test_aggtrade_extras_footprint.py \
  backend_nautilus/tests/test_no_wall_clock_backtest_paths.py \
  backend_nautilus/tests/test_missing_sim_time_fail_loud.py \
  backend_nautilus/tests/test_actor_planner.py \
  backend_nautilus/tests/test_actor_order_c1.py \
  backend_nautilus/tests/test_coverage_matrix.py \
  backend_nautilus/tests/test_coverage_matrix_doc.py \
  backend_nautilus/tests/test_imbalance_parity.py \
  backend_nautilus/tests/test_footprint_parity.py \
  backend_nautilus/tests/test_sweep_parity.py -q
```

## Notes

- Do not run builds.
- Do not promote strategy edge from Cribado PnL/WR.
- If any slice approaches the 400-line review budget, stop and split before continuing.
- First ready apply task: **1.1 RED tests for VPIN base**.
