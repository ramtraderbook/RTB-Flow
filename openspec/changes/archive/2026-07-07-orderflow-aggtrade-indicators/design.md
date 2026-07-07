# Design: OrderFlow AggTrade-Only Indicators

## Technical Approach

Add one canonical Nautilus actor/calculator family for aggTrades-only OrderFlow extensions: VPIN, VPIN toxicity gate, POI, and Unfinished Auctions. The implementation is additive, deterministic, and lives in `backend_nautilus/`.

The new actor, `AggTradeOrderFlowExtrasActor`, consumes `TradeTick` events for all state updates and `Bar` events for timeframe closes. It publishes flat keys through `RegistryAdapter` so existing YAML resolution continues to work without a new signal path.

No legacy indicator implementation is added. Legacy `backend/` may only be touched later for generator/catalog metadata if the catalog generation path is confirmed.

## Architecture Decisions

| Decision | Choice | Rationale |
|---|---|---|
| Actor shape | Single `AggTradeOrderFlowExtrasActor` | Minimizes actor-count growth and reuses one aggTrade footprint stream. |
| VPIN semantics | Fixed-volume buckets, `V=50.0 BTC`, `N=50` | VPIN is volume-synchronized, not bar-time synchronized. |
| VPIN toxicity | Percentile warmup at `2*N=100`, active at percentile >= 90 | Avoids absolute threshold overfitting and adapts to regimes. |
| POI state | Own per-TF `$10` price-level accumulators | Avoids reading `FootprintActor` registry output and removes actor-order coupling. |
| POI threshold | dominant volume > `2.0 * median(dominant_volumes)` | Simple deterministic concentration rule. |
| Unfinished Auctions | Trade-footprint two-sided high/low bin | Compatible with aggTrades-only data; no DOM claim. |
| Warmup | Publish `None`, never zero/false/empty-list before meaningful data | Prevents fabricated signals and preserves YAML non-triggering behavior. |
| Timing | Tick/bar sim-time only | Backtest/live fidelity and determinism are inviolable. |

## Data Flow

```text
aggTrades parquet/live WS
        │
        ▼
Nautilus TradeTick(timestamp, price, quantity, aggressor side)
        │
        ▼
AggTradeOrderFlowExtrasActor.on_trade_tick
        ├── VPIN bucket accumulator
        └── POI/UA per-TF price-level footprint accumulators
        │
        ├── on VPIN bucket close ──► publish vpin_* flat keys
        │
        ▼
Bar close per TF
        │
        ▼
AggTradeOrderFlowExtrasActor.on_bar
        ├── close POI period for TF
        ├── compute Unfinished Auctions for TF
        ├── reset TF footprint accumulator
        └── publish poi_*_{tf} and unfinished_auction_*_{tf}
```

## File Changes

| File | Action | Description |
|---|---|---|
| `backend_nautilus/indicators/orderflow/aggtrade_extras.py` | Create | Deterministic calculator for VPIN, toxicity, POI, UA. |
| `backend_nautilus/indicators/orderflow/aggtrade_extras_actor.py` | Create | Nautilus actor seam. |
| `backend_nautilus/backtest/engine_runner.py` | Modify | Wire actor in `build_registry_and_actors()` and `build_raw_actors_and_strategy()`. |
| `backend_nautilus/backtest/actor_planner.py` | Modify | Add actor to `FULL_ACTOR_ORDER`; map `vpin_`, `poi_`, `unfinished_auction_`. |
| `backend_nautilus/backtest/coverage_matrix.py` | Modify | Add coverage entries. |
| `backend_nautilus/tests/test_aggtrade_extras_vpin.py` | Create | VPIN calculator/actor tests. |
| `backend_nautilus/tests/test_aggtrade_extras_footprint.py` | Create | POI/UA calculator/actor tests. |
| `backend_nautilus/tests/test_actor_planner.py` | Modify | Actor count/order/prefix assertions. |
| `backend_nautilus/tests/test_coverage_matrix.py` | Modify | New coverage entries. |
| `backend_nautilus/tests/test_coverage_matrix_doc.py` | Modify | Docs coverage validation. |
| `docs/ORDERFLOW_COVERAGE_MATRIX.md` | Modify | Public contracts for new keys. |
| `docs/BACKTEST_INDICATOR_TIERS.md` | Modify | Mark new families Tier 1 after wiring/tests. |
| `manual/INDICATOR_MODULES_3X.md` | Modify | Formula, interpretation, limitations. |
| `backend/llm/semantic_catalog.yaml` | Deferred | Only update after confirming generation path. |

## Interfaces and Key Contracts

### Global VPIN keys

| Key | Type | Warmup |
|---|---|---|
| `vpin_value` | `float | None` | `None` until 50 completed buckets |
| `vpin_bucket_count` | `int` | `0` initially; count is metadata, not signal evidence |
| `vpin_current_bucket_fill` | `float` | `0.0..1.0` |
| `vpin_imbalance` | `float | None` | `None` until first completed bucket |
| `vpin_percentile` | `float | None` | `None` until 100 completed buckets |
| `vpin_toxicity_active` | `bool | None` | `None` until 100 completed buckets |
| `vpin_toxicity_level` | `str | None` | `LOW`, `NORMAL`, `HIGH`, `EXTREME`, or `None` |

### Timeframe POI keys

For `tf in {5m, 15m, 1h, 4h, 1D}`:

| Key | Type | Warmup |
|---|---|---|
| `poi_buy_count_{tf}` | `int | None` | `None` until first close for TF |
| `poi_sell_count_{tf}` | `int | None` | `None` until first close for TF |
| `poi_buy_zones_{tf}` | `list[dict] | None` | `None` until first close; then possibly `[]` |
| `poi_sell_zones_{tf}` | `list[dict] | None` | `None` until first close; then possibly `[]` |
| `poi_nearest_buy_{tf}` | `float | None` | `None` when no buy zone |
| `poi_nearest_sell_{tf}` | `float | None` | `None` when no sell zone |

Zone dict fields: `price`, `buy_vol`, `sell_vol`, `ratio`.

### Timeframe Unfinished Auction keys

| Key | Type | Warmup |
|---|---|---|
| `unfinished_auction_high_{tf}` | `bool | None` | `None` until first close or empty bar |
| `unfinished_auction_low_{tf}` | `bool | None` | `None` until first close or empty bar |
| `unfinished_auction_high_price_{tf}` | `float | None` | `None` when false/unknown |
| `unfinished_auction_low_price_{tf}` | `float | None` | `None` when false/unknown |

## Algorithm Details

### VPIN

The calculator splits every trade quantity into fixed `50.0 BTC` buckets. If a trade crosses one or more bucket boundaries, the quantity is split deterministically and assigned to the same aggressor side.

For each completed bucket:

```text
bucket_imbalance = abs(bucket_buy_volume - bucket_sell_volume) / 50.0
vpin_value = mean(last 50 bucket_imbalances)
```

`vpin_percentile` ranks current `vpin_value` against the historical completed VPIN series after at least `100` buckets. Toxicity levels:

```text
LOW: percentile < 50
NORMAL: 50 <= percentile < 90
HIGH: 90 <= percentile < 99
EXTREME: percentile >= 99
active: HIGH or EXTREME
```

### POI

Each trade updates all timeframe footprint maps using a `$10` price bin. On bar close for one timeframe:

1. Build per-level dominant volumes.
2. Compute median dominant volume.
3. Threshold = `2.0 * median`.
4. A buy POI zone requires buy volume to be dominant and `buy_vol > threshold`.
5. A sell POI zone requires sell volume to be dominant and `sell_vol > threshold`.
6. Sort zones by dominant volume descending, then price ascending for deterministic ties.
7. Cap to top 20 per side.

### Unfinished Auctions

On the same closed TF footprint:

- high bin unfinished if `buy_vol > 0` and `sell_vol > 0` at the highest price bin;
- low bin unfinished if `buy_vol > 0` and `sell_vol > 0` at the lowest price bin.

This is explicitly a trade-footprint heuristic, not a DOM/resting-liquidity auction claim.

## Actor / Builder / Planner Wiring

- Add `AggTradeOrderFlowExtrasActor` after `FootprintActor` and before `YAMLSignalStrategy`.
- Add to both actor builder paths in `engine_runner.py`.
- Add to `FULL_ACTOR_ORDER` in `actor_planner.py`; actor count becomes 23.
- Prefix mapping:
  - `vpin_` → `AggTradeOrderFlowExtrasActor`
  - `poi_` → `AggTradeOrderFlowExtrasActor`
  - `unfinished_auction_` → `AggTradeOrderFlowExtrasActor`
- No implicit dependency on `FootprintActor` is required because the new calculator maintains its own per-level state.

## Testing Strategy

Strict TDD is active. Implement RED tests before production code per slice.

### Slice tests

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest \
  backend_nautilus/tests/test_aggtrade_extras_vpin.py -q

C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest \
  backend_nautilus/tests/test_aggtrade_extras_footprint.py -q
```

### Integration/fidelity gates

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest \
  backend_nautilus/tests/test_no_wall_clock_backtest_paths.py \
  backend_nautilus/tests/test_missing_sim_time_fail_loud.py \
  backend_nautilus/tests/test_actor_planner.py \
  backend_nautilus/tests/test_actor_order_c1.py \
  backend_nautilus/tests/test_coverage_matrix.py \
  backend_nautilus/tests/test_coverage_matrix_doc.py -q
```

### Adjacent regression tests

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest \
  backend_nautilus/tests/test_imbalance_parity.py \
  backend_nautilus/tests/test_footprint_parity.py \
  backend_nautilus/tests/test_sweep_parity.py -q
```

## Rollout and Cache Invalidation

Adding a canonical actor changes `FULL_ACTOR_ORDER`; Nautilus cache hashes must change. Existing screening caches should be treated as stale for strategies using the new keys. This is expected and must be documented. No data migration is required.

## Risks and Open Questions

- `backend/llm/semantic_catalog.yaml` appears generated, but the generation script path is unresolved. Defer generator/catalog publication to the final docs/catalog slice.
- VPIN constants are intentionally simple defaults; they must be validated later via Replay Nautilus, not Cribado PnL.
- POI/UA semantics are trade-footprint approximations; docs must not claim DOM-level auction truth.
- Full implementation may exceed 400 lines; enforce auto-slicing by VPIN, gate, POI/UA, wiring, docs.
