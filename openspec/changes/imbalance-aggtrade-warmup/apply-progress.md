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
