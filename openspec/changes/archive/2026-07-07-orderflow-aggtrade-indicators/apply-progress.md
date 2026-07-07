# Apply Progress: OrderFlow AggTrade-Only Indicators

## Slice 1 — VPIN Base Calculator

Status: complete

### Files changed

- `backend_nautilus/tests/test_aggtrade_extras_vpin.py`
- `backend_nautilus/indicators/orderflow/aggtrade_extras.py`
- `openspec/changes/orderflow-aggtrade-indicators/tasks.md`

### TDD evidence

RED:

```text
pytest backend_nautilus/tests/test_aggtrade_extras_vpin.py -q
ModuleNotFoundError: No module named 'backend_nautilus.indicators.orderflow.aggtrade_extras'
```

GREEN:

```text
pytest backend_nautilus/tests/test_aggtrade_extras_vpin.py -q
9 passed in 0.12s
```

Fidelity gate:

```text
pytest backend_nautilus/tests/test_no_wall_clock_backtest_paths.py -q
3 passed in 45.67s
```

### Implemented contracts

- `VPIN_BUCKET_VOLUME = 50.0`
- `VPIN_ROLLING_WINDOW = 50`
- `VPIN_PERCENTILE_WARMUP_BUCKETS = 100`
- `vpin_value`
- `vpin_bucket_count`
- `vpin_current_bucket_fill`
- `vpin_imbalance`
- `vpin_percentile`

### Notes

- VPIN bucket state is volume-synchronized and is not reset by bar close.
- Warmup publishes `None` for `vpin_value` until 50 completed buckets and for `vpin_percentile` until 100 completed buckets.
- No actor/wiring/docs were implemented in Slice 1.

## Slice 2 — VPIN Toxicity Gate

Status: calculator keys complete; trigger-evaluator condition test deferred until actor/registry wiring exposes keys.

### Files changed

- `backend_nautilus/tests/test_aggtrade_extras_vpin.py`
- `backend_nautilus/indicators/orderflow/aggtrade_extras.py`
- `openspec/changes/orderflow-aggtrade-indicators/tasks.md`

### TDD evidence

RED:

```text
pytest backend_nautilus/tests/test_aggtrade_extras_vpin.py -q
4 failed, 9 passed — KeyError: 'vpin_toxicity_active'
```

GREEN:

```text
pytest backend_nautilus/tests/test_aggtrade_extras_vpin.py -q
13 passed in 0.17s
```

Fidelity gate:

```text
pytest backend_nautilus/tests/test_no_wall_clock_backtest_paths.py -q
3 passed in 11.48s
```

### Implemented contracts

- `vpin_toxicity_active`
- `vpin_toxicity_level`
- Levels: `LOW`, `NORMAL`, `HIGH`, `EXTREME`
- Active at percentile `>= 90`
- Warmup `None` until 100 completed buckets

## Slice 3 — POI + Unfinished Auctions Calculator

Status: complete.

### Files changed

- `backend_nautilus/tests/test_aggtrade_extras_footprint.py`
- `backend_nautilus/tests/test_aggtrade_extras_vpin.py`
- `backend_nautilus/indicators/orderflow/aggtrade_extras.py`
- `openspec/changes/orderflow-aggtrade-indicators/tasks.md`

### TDD evidence

RED:

```text
pytest backend_nautilus/tests/test_aggtrade_extras_footprint.py -q
ImportError: cannot import name 'POI_MAX_ZONES'
```

GREEN / regression:

```text
pytest backend_nautilus/tests/test_aggtrade_extras_footprint.py -q
7 passed in 0.11s
```

Combined slice regression + wall-clock gate:

```text
pytest backend_nautilus/tests/test_aggtrade_extras_vpin.py \
  backend_nautilus/tests/test_aggtrade_extras_footprint.py \
  backend_nautilus/tests/test_no_wall_clock_backtest_paths.py -q
23 passed in 11.88s
```

### Implemented contracts

- Own per-timeframe `$10` price-level accumulators.
- `poi_buy_count_{tf}`, `poi_sell_count_{tf}`.
- `poi_buy_zones_{tf}`, `poi_sell_zones_{tf}` with top-20 deterministic sorting.
- `poi_nearest_buy_{tf}`, `poi_nearest_sell_{tf}`.
- `unfinished_auction_high_{tf}`, `unfinished_auction_low_{tf}`.
- `unfinished_auction_high_price_{tf}`, `unfinished_auction_low_price_{tf}`.
- Warmup uses `None`; post-close no-zones uses empty lists/zero counts.

## Slice 4 — Nautilus Actor Seam

Status: complete.

### Files changed

- `backend_nautilus/indicators/orderflow/aggtrade_extras_actor.py`
- `backend_nautilus/tests/test_aggtrade_extras_vpin.py`
- `backend_nautilus/tests/test_aggtrade_extras_footprint.py`
- `openspec/changes/orderflow-aggtrade-indicators/tasks.md`

### Verification

```text
pytest backend_nautilus/tests/test_aggtrade_extras_vpin.py \
  backend_nautilus/tests/test_aggtrade_extras_footprint.py \
  backend_nautilus/tests/test_no_wall_clock_backtest_paths.py -q
26 passed in 11.53s
```

### Implemented contracts

- `AggTradeOrderFlowExtrasActor` consumes `TradeTick` and canonical `Bar` events.
- VPIN keys publish on bucket close.
- POI/UA keys publish on timeframe bar close.
- No time-based throttling; cadence is event-driven by bucket-close/bar-close.

## Slice 5 — Builder, Planner, Coverage Wiring

Status: complete.

### Files changed

- `backend_nautilus/backtest/actor_planner.py`
- `backend_nautilus/backtest/engine_runner.py`
- `backend_nautilus/backtest/coverage_matrix.py`
- `backend_nautilus/tests/test_actor_planner.py`

### Verification

```text
pytest backend_nautilus/tests/test_actor_planner.py \
  backend_nautilus/tests/test_actor_order_c1.py \
  backend_nautilus/tests/test_coverage_matrix.py -q
124 passed in 0.88s
```

Combined regression:

```text
pytest backend_nautilus/tests/test_aggtrade_extras_vpin.py \
  backend_nautilus/tests/test_aggtrade_extras_footprint.py \
  backend_nautilus/tests/test_no_wall_clock_backtest_paths.py \
  backend_nautilus/tests/test_actor_planner.py \
  backend_nautilus/tests/test_actor_order_c1.py \
  backend_nautilus/tests/test_coverage_matrix.py -q
150 passed in 12.21s
```

### Implemented contracts

- `FULL_ACTOR_ORDER` is now 23 actors.
- `vpin_`, `poi_`, and `unfinished_auction_` prefixes map to `AggTradeOrderFlowExtrasActor`.
- `engine_runner.py` wires actor in manual replay and raw Nautilus builder paths.
- `coverage_matrix.py` lists `vpin_*`, `poi_*`, and `unfinished_auction_*` as ready families.
- Actor-order hash changes intentionally invalidate old Nautilus caches for these keys.

## Slice 6 — Docs, Indicator Tiers, Catalog Decision

Status: complete for docs; semantic catalog update intentionally deferred.

### Files changed

- `docs/ORDERFLOW_COVERAGE_MATRIX.md`
- `docs/BACKTEST_INDICATOR_TIERS.md`
- `manual/INDICATOR_MODULES_3X.md`

### Verification

```text
pytest backend_nautilus/tests/test_coverage_matrix_doc.py -q
21 passed in 0.11s
```

### Catalog decision

`backend/llm/semantic_catalog.yaml` is marked generated by `_gen_catalog.py`, but no `_gen_catalog.py` exists in this checkout. Related scripts/catalog files were found, but not the declared generator. Per SDD design, no manual edit was made to generated catalog blocks in this slice.

## Slice 7 — Final Fidelity / Regression Verification

Status: complete.

### Verification

```text
pytest backend_nautilus/tests/test_aggtrade_extras_vpin.py \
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
207 passed in 423.99s (0:07:03)
```

Diagnostics:

```text
lens_diagnostics mode=all severity=all
No files diagnosed yet this session.
```
