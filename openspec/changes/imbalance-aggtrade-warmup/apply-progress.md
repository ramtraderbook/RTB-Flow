# Apply Progress: Imbalance AggTrade Warmup

## Slice 1 — Pure Warmup Helper

Status: complete.

### Files changed

- `backend_nautilus/indicators/orderflow/imbalance_warmup.py`
- `backend_nautilus/tests/test_imbalance_warmup.py`
- `openspec/changes/imbalance-aggtrade-warmup/tasks.md`

### TDD evidence

RED:

```text
pytest backend_nautilus/tests/test_imbalance_warmup.py -q
ModuleNotFoundError: No module named 'backend_nautilus.indicators.orderflow.imbalance_warmup'
```

GREEN:

```text
pytest backend_nautilus/tests/test_imbalance_warmup.py -q
4 passed in 0.08s
```

Regression/fidelity:

```text
pytest backend_nautilus/tests/test_imbalance_warmup.py \
  backend_nautilus/tests/test_imbalance_parity.py \
  backend_nautilus/tests/test_warmup_boundary_fidelity.py \
  backend_nautilus/tests/test_no_wall_clock_backtest_paths.py -q
21 passed in 181.03s (0:03:01)
```

### Implemented contracts

- `warm_imbalance_from_aggtrades()` filters strictly `timestamp < replay_start_ms`.
- Warmup uses only `ImbalanceCalculator.add_trade()` and `close_period()`.
- Trades are sorted by timestamp for deterministic replay.
- No runtime actor/engine wiring yet.
- No kline approximation.

## Slice 2 — Actor / Engine Wiring (partial)

Status: actor seam + builder seam complete; parquet loader/cache identity still pending.

### Files changed

- `backend_nautilus/indicators/orderflow/imbalance_actor.py`
- `backend_nautilus/backtest/engine_runner.py`
- `backend_nautilus/tests/test_imbalance_warmup.py`
- `openspec/changes/imbalance-aggtrade-warmup/tasks.md`

### TDD evidence

RED:

```text
pytest backend_nautilus/tests/test_imbalance_warmup.py -q
2 failed, 4 passed — ImbalanceActor missing seed_from_aggtrades / constructor kwargs
```

GREEN:

```text
pytest backend_nautilus/tests/test_imbalance_warmup.py -q
6 passed in 1.08s
```

Regression/fidelity:

```text
pytest backend_nautilus/tests/test_imbalance_warmup.py \
  backend_nautilus/tests/test_imbalance_parity.py \
  backend_nautilus/tests/test_actor_order_c1.py \
  backend_nautilus/tests/test_no_wall_clock_backtest_paths.py -q
20 passed in 451.85s (0:07:31)
```

### Implemented contracts

- `ImbalanceActor.seed_from_aggtrades()` replaces the actor calculator with a warmed calculator.
- `ImbalanceActor(..., imbalance_warmup_trades=None, replay_start_ms=0)` keeps default cold behavior.
- `build_registry_and_actors(..., imbalance_warmup_trades=None)` can pass preloaded warmup trades.
- `build_raw_actors_and_strategy()` can pass `backtest_config.imbalance_warmup_trades` if present.

### Remaining Slice 2 work

- Real parquet loader/window selection is not wired yet.
- Cache identity handling for warmup settings remains pending before cache builds can use this by default.
