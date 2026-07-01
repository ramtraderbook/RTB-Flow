# Design: Imbalance AggTrade Warmup

## Technical Approach

Add a bounded warmup seam around `ImbalanceActor` that replays prior aggTrades through the existing `ImbalanceCalculator` before normal replay begins. The warmup must use the same normalized trade dict and `close_period()` path as the canonical replay loop.

## Architecture Decisions

| Decision | Choice | Rationale |
|---|---|---|
| Source | aggTrades only | Klines lack price-level + aggressor-side data. |
| Formula path | `add_trade()` + `close_period()` | Preserves exact calculator semantics. |
| Boundary | `timestamp < replay_start_ms` | Prevents future leakage. |
| Default window | Configurable; target enough bars for `IMBALANCE_LOOKBACK` | Avoids arbitrary cold history while bounding runtime. |
| Cache | Include warmup config in cache identity if used in cache build | Prevents stale cache reuse. |
| Failure mode | Cold start + warning when no warmup trades | No fabricated values. |

## Data Flow

```text
aggTrades before replay_start_ms
    │ filter timestamp < replay_start_ms
    ▼
ImbalanceWarmupReplayer
    ├── normalizes trade dict {price, quantity, is_buyer_maker}
    ├── feeds ImbalanceCalculator.add_trade()
    └── emits close_period(tf) at canonical boundaries
        ▼
warmed ImbalanceCalculator._history
        ▼
normal replay starts at replay_start_ms
```

## Candidate File Changes

| File | Action |
|---|---|
| `backend_nautilus/indicators/orderflow/imbalance_warmup.py` | New warmup helper/replayer. |
| `backend_nautilus/indicators/orderflow/imbalance_actor.py` | Add optional warmup call/seam. |
| `backend_nautilus/backtest/engine_runner.py` | Pass replay_start/data_dir/config into warmup seam. |
| `backend_nautilus/backtest/cache.py` or hash inputs | Include warmup config if cache observes warmed outputs. |
| `backend_nautilus/tests/test_imbalance_warmup.py` | New deterministic/boundary tests. |
| `manual/INDICATOR_MODULES_3X.md` | Update current “no klines seed” note with aggTrades warmup design if implemented. |

## Open Design Questions

1. Should warmup be actor-owned (`ImbalanceActor._seed_from_aggtrades`) or a standalone helper called by `engine_runner`?
   - Preferred: standalone helper for easier unit testing.
2. What exact default warmup duration should be used?
   - Candidate: max lookback horizon for `IMBALANCE_LOOKBACK`, e.g. 30 days for `1D` if data exists, but this may be expensive.
3. Should first implementation support only tests/synthetic windows before connecting to full parquet loader?
   - Preferred: yes. Start with helper + synthetic tests; wire into engine only after cache/runtime cost is understood.

## Testing Strategy

RED first:

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_imbalance_warmup.py -q
```

Regression:

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest \
  backend_nautilus/tests/test_imbalance_warmup.py \
  backend_nautilus/tests/test_imbalance_parity.py \
  backend_nautilus/tests/test_warmup_boundary_fidelity.py \
  backend_nautilus/tests/test_no_wall_clock_backtest_paths.py -q
```

## Rollout Plan

Implement in two slices:

1. Pure helper + synthetic tests, no runtime wiring.
2. Engine/actor wiring + cache metadata after helper behavior is proven.

## Risks

- A full max-lookback warmup may be expensive on 155M trades. Keep the first implementation bounded and measurable.
- Incorrect boundary logic can leak future data. Boundary tests are mandatory.
- Cache behavior must be explicit before enabling in screening cache builds.
