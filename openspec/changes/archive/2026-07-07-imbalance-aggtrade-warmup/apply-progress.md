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

## Slice 2 — Loader / Cache Identity Completion

Status: complete.

### Files changed

- `backend_nautilus/backtest/config.py`
- `backend_nautilus/backtest/data_loader.py`
- `backend_nautilus/backtest/engine_runner.py`
- `backend_nautilus/backtest/cache.py`
- `backend_nautilus/backtest/nautilus_cache.py`
- `scripts/build_cache_nautilus.py`
- `backend_nautilus/tests/test_data_loader.py`
- `backend_nautilus/tests/test_imbalance_warmup.py`
- `backend_nautilus/tests/test_cache_contract.py`
- `openspec/changes/imbalance-aggtrade-warmup/tasks.md`

### Implemented contracts

- Added typed `BacktestConfig` fields:
  - `imbalance_warmup_enabled: bool = False`
  - `imbalance_warmup_lookback_days: int = 0`
  - `imbalance_warmup_trades: Optional[List[dict[str, Any]]] = None`
- Added `DataLoader.load_agg_trades_before()` with bounded UTC-day candidate loading.
- Loader includes same-day pre-start rows and filters after loading with `warmup_start_ms <= timestamp < replay_start_ms`.
- Engine runner preserves explicit injected warmup trades, keeps default cold behavior, and loads parquet rows only when warmup is enabled.
- Cache actor-plan metadata includes Imbalance warmup settings when enabled, changing `actor_plan_hash` and cache filenames across enabled/lookback settings.
- Cache code hash now includes `data_loader.py` and `config.py` because those files shape warmed cache outputs.
- `scripts/build_cache_nautilus.py` exposes opt-in `--imbalance-warmup-days`; default `0` preserves cold cache behavior.

### TDD / regression evidence

Initial focused test run exposed two issues and was fixed:

```text
pytest backend_nautilus/tests/test_data_loader.py backend_nautilus/tests/test_imbalance_warmup.py backend_nautilus/tests/test_cache_contract.py -q
2 failed, 36 passed
```

GREEN focused suite:

```text
pytest backend_nautilus/tests/test_data_loader.py backend_nautilus/tests/test_imbalance_warmup.py backend_nautilus/tests/test_cache_contract.py -q
38 passed in 2.00s
```

Regression/fidelity:

```text
pytest backend_nautilus/tests/test_cache_key_from_context.py \
  backend_nautilus/tests/test_cache_build_core_chunk_math.py \
  backend_nautilus/tests/test_imbalance_parity.py \
  backend_nautilus/tests/test_warmup_boundary_fidelity.py \
  backend_nautilus/tests/test_no_wall_clock_backtest_paths.py -q
32 passed in 159.55s (0:02:39)
```

CLI cache identity dry-run:

```text
python scripts/build_cache_nautilus.py --from 2026-03-01 --to 2026-03-01 --imbalance-warmup-days 2 --dry-run
Plan: f7bf7ab944c116b0 (full canonical)
Imbalance warmup: aggTrades 2d, boundary timestamp<replay_start_ms
```

Static checks:

```text
git diff --check
python -m py_compile backend_nautilus/backtest/config.py backend_nautilus/backtest/data_loader.py backend_nautilus/backtest/engine_runner.py backend_nautilus/backtest/cache.py backend_nautilus/backtest/nautilus_cache.py scripts/build_cache_nautilus.py
```

## Review Fix — Warmed Cache Evaluator Identity

Status: complete.

### Files changed

- `backend_nautilus/backtest/nautilus_cache_evaluator.py`
- `scripts/run_backtest_nautilus.py`
- `backend_nautilus/tests/test_cache_contract.py`

### Evidence

Reviewer found that cache build could create warmed Imbalance cache identities, but the evaluator always resolved the default cold cache context. Fixed by adding warmup settings to both single and batch cache evaluators and forwarding `--imbalance-warmup-days` from `scripts/run_backtest_nautilus.py`.

```text
pytest backend_nautilus/tests/test_cache_contract.py backend_nautilus/tests/test_batch_evaluator.py -q
33 passed, 3 skipped in 1.77s
```

```text
pytest backend_nautilus/tests/test_cache_key_from_context.py \n  backend_nautilus/tests/test_cache_build_core_chunk_math.py \n  backend_nautilus/tests/test_data_loader.py \n  backend_nautilus/tests/test_imbalance_warmup.py -q
33 passed in 1.27s
```

### Implemented contracts

- `evaluate_from_nautilus_cache()` can resolve warmed cache keys.
- `batch_evaluate_from_nautilus_cache()` can resolve warmed cache keys.
- Cold evaluator no longer silently consumes warmed cache artifacts; it detects stale identity.
- `scripts/run_backtest_nautilus.py --imbalance-warmup-days N --use-nautilus-cache` forwards matching evaluator identity.

## Review Fix — Batch Warmed Cache Consumers

Status: complete.

### Files changed

- `scripts/run_batch_nautilus.py`
- `backend_nautilus/generator/nautilus_batch_worker.py`
- `backend_nautilus/tests/test_nautilus_batch_worker.py`

### Evidence

Reviewer noted that non-single cache consumers could still call `batch_evaluate_from_nautilus_cache()` without warmup identity args. Fixed the batch CLI and generator batch worker to forward `imbalance_warmup_days` when configured.

```text
pytest backend_nautilus/tests/test_nautilus_batch_worker.py::test_worker_forwards_imbalance_warmup_days_to_cache_evaluator \n  backend_nautilus/tests/test_cache_contract.py \n  backend_nautilus/tests/test_batch_evaluator.py -q
34 passed, 3 skipped in 1.96s
```

```text
git diff --check
python -m py_compile scripts/run_batch_nautilus.py scripts/run_backtest_nautilus.py \n  backend_nautilus/generator/nautilus_batch_worker.py \n  backend_nautilus/backtest/nautilus_cache_evaluator.py
```

## Review Fix — Generator Dispatch Warmup Propagation

Status: complete.

### Files changed

- `backend/api/generator_routes.py`
- `backend/generator/models.py`
- `backend/generator/llm_designer/iterator.py`
- `backend_nautilus/backtest/cache.py`
- `backend_nautilus/tests/test_cache_contract.py`
- `tests/test_nautilus_dispatch.py`

### Evidence

Extended warmed cache identity propagation through Generator API/manual/auto/LLM config producers and cache coverage preflight. `check_nautilus_cache_coverage()` now resolves the warmed actor-plan identity and prints the matching build command.

```text
pytest backend_nautilus/tests/test_cache_contract.py \n  backend_nautilus/tests/test_nautilus_batch_worker.py::test_worker_forwards_imbalance_warmup_days_to_cache_evaluator \n  backend_nautilus/tests/test_batch_evaluator.py -q
35 passed, 3 skipped in 1.93s
```

```text
git diff --check
python -m py_compile backend_nautilus/backtest/cache.py \n  backend_nautilus/generator/nautilus_batch_worker.py \n  backend/generator/models.py backend/generator/llm_designer/iterator.py \n  backend/api/generator_routes.py scripts/run_batch_nautilus.py
```

Note: root `tests/test_nautilus_dispatch.py` requires backend env/secrets and cache coverage fixtures; focused direct run failed in this temp worktree because Binance keys/cache were absent, before endpoint assertions could validate. The edited assertions are retained for the project test environment.
