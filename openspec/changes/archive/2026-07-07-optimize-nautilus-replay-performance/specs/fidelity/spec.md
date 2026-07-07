# Delta for Fidelity

## ADDED Requirements

### Requirement: Shared Klines Cache Identity

When multiple actors load klines for the same `(data_dir, symbol, replay_start_ms)`, they MUST receive identical warmup data. The shared klines cache MUST NOT alter, filter, or reorder bars beyond what a full independent load would produce.

#### Scenario: Cache produces identical warmup data

- GIVEN a backtest run with N actors that each call `_load_klines_df()`
- WHEN the shared klines cache returns the DataFrame to each actor
- THEN every actor receives the exact same DataFrame (same rows, same order, same dtypes) as if it had loaded all parquet files independently

#### Scenario: Cache invalidation on teardown

- GIVEN a completed backtest run that populated the shared klines cache
- WHEN `clear_klines_cache()` is called during engine teardown
- THEN the cache dict is empty and no stale DataFrames persist across independent backtest runs

### Requirement: Bounded Warmup Fidelity Parity

Bounded warmup (loading only the parquet files needed for declared `max_bars` per actor) MUST produce indicator values identical to a full-load warmup. The bounded path eliminates redundant I/O without losing any history that indicators depend on.

#### Scenario: Bounded warmup matches full warmup for every indicator value

- GIVEN a backtest with bounded warmup enabled (actor-declared `max_bars` + 20% headroom + lookback_days file filtering)
- WHEN indicator registry values at every 5s tick are compared against a full-load warmup run on the same data/strategy/config
- THEN all indicator values match within 1e-10 absolute tolerance

#### Scenario: Bounded warmup never truncates required history

- GIVEN an actor that declares `max_bars_needed = N`
- WHEN the bounded warmup helper computes the lookback window
- THEN it loads at least `N * 1.2` bars of history (20% headroom) and at least all parquet files in `[replay_start - lookback_days, replay_start]`

### Requirement: Vectorized Bar Conversion Fidelity Parity

The vectorized `bars_from_df()` and `_resample_klines()` implementations (replacing `iterrows()` loops) MUST produce OHLCV/bar outputs equivalent to the previous `iterrows()` implementation on both synthetic and representative real data.

#### Scenario: Vectorized bars_from_df matches iterrows bars_from_df

- GIVEN a representative aggTrades DataFrame from real BTCUSDT data
- WHEN vectorized `bars_from_df()` output is compared value-by-value against the previous `iterrows()` implementation
- THEN all bar fields (open, high, low, close, volume, timestamp) match exactly (bit-exact for floats representable in FP64)

#### Scenario: Vectorized _resample_klines matches iterrows _resample_klines

- GIVEN a 1m klines DataFrame covering at least 30 days
- WHEN vectorized `_resample_klines()` output for each TF (5m, 15m, 1h, 4h, 1D) is compared against the previous `iterrows()` implementation
- THEN all resampled bar counts and field values match within 1e-10 absolute tolerance

#### Scenario: Vectorized conversion on synthetic edge cases

- GIVEN a synthetic klines DataFrame with edge cases (single-bar TF buckets, gaps between buckets, duplicate open_times)
- WHEN `bars_from_df()` and `_resample_klines()` process this data
- THEN outputs are well-defined, no NaN/inf values appear, and results match the iterrows reference

### Requirement: Verbose Guard

Normal UI/API/CLI backtest execution MUST NOT produce per-tick verbose logging unless explicitly requested. The `verbose` flag defaults to `False` in all non-debug execution paths.

#### Scenario: Default verbose is False in BacktestConfig

- GIVEN a BacktestConfig created without explicit `verbose` argument
- WHEN the config is used to initialize a backtest run via CLI, API, or UI
- THEN `config.verbose` is `False` and no per-tick logging occurs

#### Scenario: Explicit verbose=True still works

- GIVEN a CLI invocation with `--verbose`
- WHEN the backtest runs
- THEN detailed progress and debug logging is produced as before

## MODIFIED Requirements

### Requirement: Determinism Gate

Same config + same data MUST produce bit-exact identical trades, metrics, and PnL across repeated runs. No wall-clock dependency in any decision path.

(Previously: Determinism applied to general replay; now it MUST also gate any changes to replay startup, warmup loading, or bar conversion paths)

#### Scenario: Triple-run determinism

- GIVEN a backtest config with fixed data and parameters
- WHEN the backtest runs three times sequentially
- THEN all three runs produce identical trade lists, PnL values, and aggregate metrics

#### Scenario: No wall-clock leak

- GIVEN indicator or signal code that uses timestamps
- WHEN backtest mode is active
- THEN all time references resolve to sim-time (`trade["timestamp"]`); `time.monotonic()` or `datetime.now()` MUST NOT appear in decision paths

#### Scenario: Determinism after optimization changes

- GIVEN a backtest run with shared klines cache, bounded warmup, and vectorized conversion all active
- WHEN compared against a baseline run without these optimizations (same data/strategy/config)
- THEN trade lists, PnL values, and aggregate metrics are bit-exact identical

## REMOVED Requirements

None.