# Delta for wfo-spike (Fase 6B-full: WFO + Optuna)

## MODIFIED Requirements

### Requirement: Module Isolation and No New Dependencies

The `wfo/` module MUST import only from
`backend_nautilus/analysis/{contracts,loader}`, the Python standard
library, and — for `backend_nautilus/analysis/wfo/optimizer.py` only —
`optuna` (pinned `==4.9.0` in `requirements-nautilus.txt`). No other file in
`wfo/` MUST import `optuna` or any other new third-party dependency. It
MUST NOT modify `run_backtest_nautilus.py::main()` into an importable
callable.
(Previously: no file under `wfo/` could import Optuna or any third-party
package at all.)

#### Scenario: Optuna import confined to optimizer.py

- GIVEN the `backend_nautilus/analysis/wfo/` package
- WHEN its source files are inspected for imports
- THEN only `optimizer.py` imports `optuna`
- AND no other file in the package imports `optuna` or any other package
  absent from the project's pre-6B dependency set

#### Scenario: main() remains subprocess-only

- GIVEN `scripts/run_backtest_nautilus.py`
- WHEN this change is applied
- THEN `main()` still exits via `sys.exit` calls and is not imported as a
  callable by any file under `backend_nautilus/analysis/wfo/` or
  `scripts/run_wfo_nautilus.py`

---

### Requirement: WfoReport Contract

`backend_nautilus/analysis/wfo/report.py` MUST define `WfoReport`/`FoldResult`
dataclasses serializable to `wfo.json`. Each `FoldResult` MUST carry
`is_metrics`, `oos_metrics`, `decay_pct`, and (when `--optimize` is used) a
`params` dict holding the fold's best-found parameters. `WfoReport` MUST
carry `oos_profitable_count`, `verdict`, `fitness_metric` (default
`"sharpe_ratio"`), and a `dsr` field computed via Familia A's
`stats/dsr.py::run_dsr(is_returns, n_trials=<completed trials for that
fold>)` whenever `--optimize` was used; `dsr` MUST remain `null` for
fixed-param (non-`--optimize`) runs. `decay_pct` MUST stay derived from
`total_pnl_pct` regardless of `fitness_metric`.
(Previously: `dsr` was always hardcoded `null` and `FoldResult` had no
`params` field.)

#### Scenario: dsr is real when --optimize is used

- GIVEN a completed `--optimize` WFO run where a fold's Optuna study
  completed 12 trials (some pruned/errored)
- WHEN `wfo.json` is written
- THEN that fold's `dsr` is computed via `run_dsr` using only the count of
  **successfully completed** trials as `n_trials`

#### Scenario: dsr stays null without --optimize

- GIVEN a fixed-param WFO run (no `--optimize`)
- WHEN `wfo.json` is inspected
- THEN `dsr` is `null`, matching pre-6B behavior

#### Scenario: fitness_metric may diverge from decay_metric

- GIVEN a `--optimize` run with `--fitness-metric calmar_ratio`
- WHEN `wfo.json` is written
- THEN `fitness_metric == "calmar_ratio"` while `decay_pct` is still computed
  from `total_pnl_pct`

---

### Requirement: WFO CLI with Runaway-Cost Guard

`scripts/run_wfo_nautilus.py` MUST accept all pre-6B flags plus `--optimize`,
`--n-trials N`, `--fitness-metric` (default `sharpe_ratio`), and
`--min-trades`. When `--optimize` is set, the printed dry-run/confirmation
wall-time estimate MUST include `n_trials × IS_cost` per fold (summed
across folds) in addition to the existing OOS cost, before any subprocess
is launched.
(Previously: the estimate only covered one IS + one OOS replay per fold.)

#### Scenario: Optimize dry-run estimate includes trial cost

- GIVEN `run_wfo_nautilus.py --optimize --n-trials 30 --k-folds 3 --dry-run`
- WHEN the command runs
- THEN the printed estimate includes `30 × IS_cost` per fold (not just one
  IS replay) summed across all 3 folds, plus OOS cost, and no subprocess
  is launched

---

## ADDED Requirements

### Requirement: Search-Space Extractor

A pure function MUST derive the tunable parameter list from a loaded
strategy dict using a hardcoded allow-list: numeric `value`s on required and
optional conditions, `optional_conditions.min_required`, and
`exit_config` numeric fields (`stop_loss.value`/`offset_pct`,
`take_profit.value`, `take_profit_2.value`,
`trailing.pct`/`activation_rr`/`offset_pct`, `tp1_close_pct`,
`max_hold_seconds`). It MUST NOT emit indicator, module, operator,
timeframe, or non-numeric (bool/string) conditions, and MUST be
deterministic.

#### Scenario: Only allow-listed numeric fields are extracted

- GIVEN a strategy YAML with numeric conditions, a bool condition, and a
  full `exit_config`
- WHEN the extractor runs
- THEN it returns field-paths only for the allow-listed numeric fields
- AND it excludes indicator/module/operator/timeframe and the bool condition

#### Scenario: Extraction is deterministic

- GIVEN the same strategy dict
- WHEN the extractor runs twice
- THEN both calls return an identical, order-stable field-path list

---

### Requirement: Temp-YAML Writer with Round-Trip Guard

Given a base strategy dict and a trial's parameter values, a writer MUST
deep-copy the base, mutate only the allow-listed leaf fields, and
`yaml.safe_dump` the result under the base's original filename into a
per-trial temp directory that preserves the schema `strategy_loader`
expects. Loading the written variant back through the real
`strategy_loader` MUST yield the overridden values, not a schema default.

#### Scenario: Overridden value survives load-back

- GIVEN a trial overrides `exit_config.stop_loss.value`
- WHEN the variant file is loaded via the real `strategy_loader`
- THEN the loaded strategy's `stop_loss.value` equals the trial's
  overridden value, not the base's original or any default

#### Scenario: Unrelated fields are preserved unchanged

- GIVEN a trial mutates only two allow-listed fields
- WHEN the variant is loaded back
- THEN every other field matches the base strategy exactly

---

### Requirement: Per-Fold Optuna Optimizer

`wfo/optimizer.py` MUST run an Optuna TPE study per fold, where each trial
runs one fresh IS replay through the existing guarded `fold_runner` seam
(never `--use-nautilus-cache`, always `nautilus_trade_fill`, with the same
read-back hard-fail on wrong `execution_mode`/`validation_status`), scores
the trial via the configured fitness metric read from `load_run(...).metrics`,
and prunes trials whose trade count is below `--min-trades`. It MUST return
the best params and the count of successfully completed trials, and MUST
assert no trial's argv date window overlaps the fold's OOS window.

#### Scenario: Trial reuses the guarded replay path

- GIVEN an optimizer trial
- WHEN its replay subprocess argv is constructed
- THEN it never contains `--use-nautilus-cache` and enforces the same
  `nautilus_trade_fill`/`VALIDATED` read-back guard as fixed-param runs

#### Scenario: Trial-scoped stale-dir isolation

- GIVEN trial N and trial N-1 share the same strategy name and IS date
  window
- WHEN trial N reads its `metrics.json`
- THEN it reads only its own trial-id-scoped results directory, never
  trial N-1's

#### Scenario: No OOS leakage into trial argv

- GIVEN a fold's OOS window
- WHEN any trial's replay argv is built
- THEN its date range does not overlap the fold's OOS window

#### Scenario: Low-trade trials are pruned and excluded from DSR

- GIVEN a trial's completed replay reports fewer trades than `--min-trades`
- WHEN the optimizer aggregates results
- THEN the trial is pruned and excluded from the fold's completed-trial
  count fed to `run_dsr`

---

### Requirement: Trade-Level MCPT Reference Only

The optimizer's report MAY reference Familia A's existing trade-level
`stats/montecarlo.py` permutation as supplementary evidence, explicitly
labeled as NOT equivalent to a classical (Masters/Aronson) price-level MCPT
p-value. No price-level or aggTrades-stream permutation MUST be added by
this change.

#### Scenario: No price-level permutation code is added

- GIVEN the `wfo/` package after this change
- WHEN its source is inspected
- THEN no function permutes the price/aggTrades stream, and any MCPT
  reference in the report is trade-level and explicitly labeled as such

---

### Requirement: Mocked Optuna and Subprocess Testability

The optimizer's test suite MUST mock the Optuna study and the replay
subprocess (tied to the real argv-building function, not a re-implemented
copy), so no real replay executes in CI. Extractor and writer determinism
tests MUST run without any subprocess.

#### Scenario: Optimizer tests run without real replays

- GIVEN the `optimizer.py` test suite
- WHEN it runs in CI
- THEN Optuna trial execution and subprocess calls are mocked, and no real
  Nautilus replay is launched
