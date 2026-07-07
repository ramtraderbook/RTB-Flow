# Robustness Analysis (Familia A) Specification

## Purpose

A decoupled post-processing layer (`backend_nautilus/analysis/`) that reads
existing Nautilus backtest JSON artifacts (`trades.json`, `metrics.json`,
`equity.json`) and emits a deterministic `report.json` verdict answering
"is this edge robust, or did we get lucky / overfit?" before a strategy is
promoted toward paper trading. This is a NEW capability — full spec, no
prior behavior to modify.

## Requirements

### Requirement: Artifact Loader (A1)

The system MUST load `trades.json`, `metrics.json`, and `equity.json` from a
given results directory into typed dataclasses (`contracts.py`) without
executing any backtest logic.

Each loaded trade MUST expose: `id`, `strategy_name`, `direction`,
`entry_time` (ms), `entry_price`, `exit_time` (ms), `exit_price`,
`exit_reason`, `pnl_gross`, `pnl_net`, `pnl_pct`, `duration_seconds`,
`max_favorable`, `max_adverse`, `convergence_score`, `market_mode`,
`position_size_usdt`, `leverage`, `entry_fee`, `exit_fee`, `is_partial`.

`initial_capital` MUST be read from `metrics.json` as a run-level value
(trades carry no per-trade `initial_capital` field).

#### Scenario: Loading a valid results directory

- GIVEN a `results/nautilus_<run>/` dir containing `trades.json`,
  `metrics.json`, `equity.json`
- WHEN the loader is invoked with that path
- THEN it returns typed trade objects with all required fields populated
- AND `initial_capital` is taken from `metrics.json`

#### Scenario: Missing artifact file

- GIVEN a results dir missing `equity.json`
- WHEN the loader is invoked
- THEN it raises a clear, typed error identifying the missing file
- AND does not silently substitute empty data

### Requirement: Shared Returns Convention

Familia A MUST compute per-trade returns as `pnl_net / initial_capital`,
use `ddof=1` for standard deviation, and annualize Sharpe as
`sharpe * sqrt(365)` (365-day 24/7 crypto calendar) — matching
`backend_nautilus/backtest/metrics.py` `BacktestMetrics.calculate()`
exactly. No component MAY define an alternate returns series.

#### Scenario: Returns series matches engine convention

- GIVEN a loaded set of trades and an `initial_capital`
- WHEN any Familia A component computes returns
- THEN each value equals `trade.pnl_net / initial_capital`
- AND aggregate std uses `ddof=1`
- AND any Sharpe figure is annualized via `* sqrt(365)` (365-day 24/7 crypto calendar)

> **Annualization semantics (JD-R4):** Sharpe and Sortino are annualized by a
> FIXED `sqrt(365)` 24/7-crypto-calendar factor — the SAME multiplier for every
> strategy, so the ratios stay directly comparable across strategies and windows.
> They are intentionally NOT trade-frequency-adjusted: a frequency-based
> annualization was tried and reverted because it made ratios explode on
> clustered or short-window runs (e.g. 2 trades in 1 second → Sharpe ~624 vs the
> same distribution over 365 days → ~0.11). Known trade-off of a fixed factor: it
> can flatter a low-frequency strategy that happened to land a lucky high
> per-trade Sharpe, since the multiplier does not penalize thin sampling.

### Requirement: Bootstrap Confidence Intervals (A2)

The system MUST compute bootstrap confidence intervals for total PnL and
max drawdown by resampling trades with a seeded `numpy.random.default_rng`,
using `numpy.percentile` for interval bounds.

#### Scenario: Deterministic bootstrap output

- GIVEN the same trade set and the same seed
- WHEN bootstrap CI is run twice
- THEN both runs produce byte-identical PnL and drawdown interval bounds

#### Scenario: Different seed changes resampling but not determinism

- GIVEN the same trade set with two different seeds
- WHEN bootstrap CI is run once per seed
- THEN the resulting intervals MAY differ between seeds
- AND each seed's result is independently reproducible

### Requirement: Monte Carlo Trade-Order Permutation (A3)

The system MUST permute the observed trade order (seeded) to build a
distribution of final PnL and max drawdown outcomes, and MUST report the
percentile rank of the actually observed path within that distribution.

#### Scenario: Percentile rank of observed path

- GIVEN a trade sequence and its permutation distribution
- WHEN Monte Carlo analysis completes
- THEN the report includes the observed path's percentile rank within the
  simulated distribution

#### Scenario: Seeded determinism

- GIVEN the same trades and seed
- WHEN Monte Carlo is run twice
- THEN both runs produce byte-identical distributions and percentile ranks

### Requirement: Deflated Sharpe Ratio (A4)

The system MUST compute the Deflated Sharpe Ratio (Bailey & López de Prado)
using `math.erf` for the normal CDF. `n_trials` MUST be an explicit,
required input — the system MUST NOT default it to `1` or any other value.
The effective `n_trials` used MUST be echoed into `report.json`.

#### Scenario: Missing n_trials is rejected

- GIVEN a DSR computation invoked without `n_trials`
- WHEN the analysis runs
- THEN it fails with an explicit error requiring `--n-trials`
- AND no DSR value is silently computed with a default trial count

#### Scenario: DSR decreases as declared trials increase

- GIVEN a fixed Sharpe ratio and trade count
- WHEN DSR is computed at `n_trials=1` and again at `n_trials=100`
- THEN the DSR at `n_trials=100` is strictly lower than at `n_trials=1`

### Requirement: What-If Trade-Level Scenarios (A5)

The system MUST compute deterministic, pure-arithmetic what-if scenarios
over the trade list: excluding the top-3 winning trades by `pnl_net`,
applying a high-fee multiplier, and simulating missed-signal exclusion.

#### Scenario: Excluding top-3 winners lowers total PnL

- GIVEN a trade set with at least 3 winning trades
- WHEN the top-3-winners-excluded scenario is computed
- THEN resulting total PnL is strictly lower than the baseline total PnL

#### Scenario: What-if scenarios are deterministic

- GIVEN the same trade set
- WHEN what-if scenarios are computed twice
- THEN both runs produce identical numeric results (no randomness involved)

### Requirement: PBO / CSCV Overfitting Check (A6)

The system MUST compute a Probability of Backtest Overfitting (PBO) via
combinatorial symmetric cross-validation over the single strategy's trade
history. When the trade count is insufficient to form meaningful
combinatorial splits, the system MUST emit an explicit "insufficient data"
verdict instead of a numeric PBO value.

#### Scenario: Sufficient trade history produces a PBO value

- GIVEN a trade history long enough to split into meaningful submatrices
- WHEN PBO/CSCV analysis runs
- THEN the report includes a numeric PBO estimate

#### Scenario: Insufficient trade history

- GIVEN a trade history too short to split meaningfully
- WHEN PBO/CSCV analysis runs
- THEN the report emits an explicit "insufficient data" verdict
- AND does not report a misleading numeric PBO value

### Requirement: Runner and CLI (A7)

The system MUST provide a runner (`runner.py`) and CLI
(`scripts/run_robustness.py`) that consume a single results directory and
emit `report.json` at `results/<run>/robustness.json`. The report MUST
include, at minimum, `montecarlo`, `overfit_stats`, and `whatif` blocks,
plus run identity, the echoed RNG seed, and the echoed `n_trials`.

#### Scenario: End-to-end run against an existing results dir

- GIVEN any existing `results/nautilus_*/` directory with valid artifacts
- WHEN `scripts/run_robustness.py` is invoked against it with a seed and
  `--n-trials`
- THEN `results/<run>/robustness.json` is written
- AND it contains `montecarlo`, `overfit_stats`, `whatif`, run identity,
  echoed seed, and echoed `n_trials`

#### Scenario: Byte-identical determinism across two runs

- GIVEN identical inputs and identical seed/`n_trials`
- WHEN the CLI is run twice
- THEN `json.dumps(report, sort_keys=True)` output is byte-identical
  between the two runs

### Requirement: Backend API Routes (A8)

The system MUST expose backend API routes to launch a robustness analysis
as a subprocess, poll its status, and retrieve its result, mirroring the
pattern in `backend_nautilus/api/backtest_routes.py` (POST launch,
subprocess.Popen, GET status, GET result).

#### Scenario: Launch, poll, and retrieve a run

- GIVEN a valid results directory reference
- WHEN a client POSTs a launch request
- THEN the API starts a subprocess and returns a job identifier
- AND a subsequent GET status call reports progress until completion
- AND a subsequent GET result call returns the completed `report.json`
  content once the job finishes

### Requirement: Determinism (Cross-Cutting)

Every resampling or permutation operation in Familia A MUST use
`numpy.random.default_rng(seed)`. The seed MUST be echoed into the output
artifact. A dedicated determinism test MUST assert that two runs with
identical inputs produce byte-identical `report.json` output via
`json.dumps(sort_keys=True)` comparison, mirroring
`backend/tests/test_backtest_determinism.py`.

#### Scenario: Determinism test exists and passes

- GIVEN the Familia A test suite
- WHEN the determinism test runs `run_robustness.py` twice with identical
  seed and inputs
- THEN it asserts the two `report.json` outputs are byte-identical
- AND the test fails if any RNG usage is unseeded

### Requirement: Module Isolation

The `backend_nautilus/analysis/` module MUST NOT import from
`indicators/`, `signals/`, or `depth/`. It MUST NOT execute or trigger any
new backtest run. It MUST NOT introduce any new third-party dependency
beyond `numpy` and the Python standard library (no `scipy`, no `optuna`).

#### Scenario: Import isolation is enforced

- GIVEN the Familia A module source tree
- WHEN static analysis or a dedicated test inspects its imports
- THEN no import originates from `indicators/`, `signals/`, or `depth/`

#### Scenario: No new dependencies

- GIVEN the project's dependency manifest before and after this change
- WHEN Familia A is implemented
- THEN the only additions relied upon are `numpy` and stdlib modules
  (`math`, `itertools`, `json`, etc.) — no `scipy`, no `optuna`
