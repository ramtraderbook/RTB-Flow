# Walk-Forward Optimization Spike (3-fold, Fixed Params) Specification

## Purpose

Delta spec for the Paso 6 Familia B de-risking spike. Defines what MUST be
true after this change is applied: a new module
`backend_nautilus/analysis/wfo/` orchestrates fresh, fidelity-correct
`nautilus_trade_fill` Nautilus replays across purged, non-overlapping IS/OOS
folds for one YAML strategy, and emits a `wfo.json` verdict. Fixed-parameter
runs are the baseline; the Fase 6B-full extension adds an opt-in per-fold
Optuna TPE parameter search (`--optimize`) that runs each trial through the
same guarded fresh-replay seam and computes a real `dsr` from the completed
trials. Still excludes `run_backtest_nautilus.py::main()` refactor,
multi-strategy runs, price-level MCPT, Fase 6C scenarios, and any frontend
surface — all explicit non-goals of this capability.

---

## Requirements

### Requirement: Purged Fold Generation

`backend_nautilus/analysis/wfo/purged_folds.py` MUST generate deterministic,
non-overlapping `FoldSpec`s from a window (`from`, `to`), `k_folds`, and
`is_days`/`oos_days`/`purge_days`/`embargo_days` parameters, using only
stdlib `datetime` math — no I/O, no RNG, no network calls. Folds MUST be
**rolling** (walk-forward): each fold's OOS range MUST be strictly after its
own IS range, and IS windows for later folds MUST roll forward in time
(consecutive folds do not share the same IS start).

#### Scenario: Fold generation is deterministic

- GIVEN a window `from=2026-02-13, to=2026-05-31`, `k_folds=3`,
  `is_days=10`, `oos_days=5`, `purge_days=1`, `embargo_days=1`
- WHEN `generate_purged_folds(...)` is called twice with identical arguments
- THEN both calls return an identical list of `FoldSpec`s (same
  `is_from`/`is_to`/`oos_from`/`oos_to` for every fold, byte-for-byte equal
  when serialized)

#### Scenario: OOS strictly follows IS within each fold (rolling, not anchored)

- GIVEN the same window and parameters as above
- WHEN the fold list is generated
- THEN for every fold, `oos_from` is strictly greater than `is_to`
- AND across consecutive folds, each fold's `is_from` is later than the
  previous fold's `is_from` (rolling IS windows, not a fixed anchor)

#### Scenario: Purge and embargo gap is enforced in every fold

- GIVEN any valid set of `is_days`/`oos_days`/`purge_days`/`embargo_days`
  greater than zero
- WHEN a fold is generated
- THEN `is_to` (after subtracting `purge_days`) plus `embargo_days` is
  strictly less than `oos_from` for that fold
- AND this invariant is checked and asserted for every fold in the returned
  list, not only the first

#### Scenario: Folds do not overlap across the requested window

- GIVEN a window and `k_folds >= 2`
- WHEN the fold list is generated
- THEN no fold's IS or OOS date range overlaps another fold's IS or OOS date
  range

---

### Requirement: Fresh-Replay Orchestration Per Fold

`backend_nautilus/analysis/wfo/fold_runner.py` MUST run one subprocess per IS
segment and one subprocess per OOS segment of every fold, invoking
`scripts/run_backtest_nautilus.py` with `--execution-mode
nautilus_trade_fill`, and MUST collect each segment's metrics via Familia
A's `backend_nautilus/analysis/loader.py::load_run`. It MUST NOT call
`run_backtest_nautilus.py::main()` in-process and MUST NOT construct or pass
`--use-nautilus-cache` under any code path.

#### Scenario: Constructed argv always requests fresh Nautilus fills

- GIVEN a fold with an IS segment and an OOS segment
- WHEN the orchestrator builds the subprocess argv for either segment
- THEN the argv contains `--execution-mode nautilus_trade_fill` (or the
  flag is omitted and the invoked script's own default resolves to
  `nautilus_trade_fill`, verified by read-back per the fidelity guard below)
- AND the argv never contains the substring `--use-nautilus-cache`

#### Scenario: Each segment produces metrics collected via load_run

- GIVEN an IS or OOS subprocess run completes successfully and writes its
  output directory
- WHEN the orchestrator processes that segment
- THEN it calls `load_run(output_dir)` from
  `backend_nautilus/analysis/loader.py` to obtain that segment's metrics
- AND it does not duplicate or reimplement result-file parsing logic

#### Scenario: One strategy per orchestration run

- GIVEN a fold runner invocation
- WHEN subprocess argv is constructed for every IS/OOS segment across all
  folds
- THEN every segment's `--strategy` argument is identical (the single
  strategy chosen for that run)

---

### Requirement: Post-Run Fidelity Read-Back Guard

After each IS or OOS segment's subprocess completes, the orchestrator MUST
read that segment's `metrics.json` and hard-fail the entire WFO run if
`execution_mode != "nautilus_trade_fill"` or if `validation_status !=
"VALIDATED"`. This guard MUST NOT be skippable by a config flag.

#### Scenario: Wrong execution_mode aborts the run

- GIVEN a completed segment's `metrics.json` reports
  `execution_mode="compat_fixed_slippage"` (or any value other than
  `"nautilus_trade_fill"`)
- WHEN the orchestrator reads back that segment's metrics
- THEN the WFO run is hard-failed with an error identifying the offending
  fold/segment, and no `wfo.json` verdict is produced from that run

#### Scenario: Non-VALIDATED status aborts the run

- GIVEN a completed segment's `metrics.json` reports
  `validation_status="warn"` (or any value other than `"VALIDATED"`) — for
  example because `--planner-mode` warn escape hatch was engaged upstream
- WHEN the orchestrator reads back that segment's metrics
- THEN the WFO run is hard-failed with an error identifying the offending
  fold/segment, and no `wfo.json` verdict is produced from that run

#### Scenario: Correct fidelity fields allow the run to proceed

- GIVEN a completed segment's `metrics.json` reports
  `execution_mode="nautilus_trade_fill"` and `validation_status="VALIDATED"`
- WHEN the orchestrator reads back that segment's metrics
- THEN processing continues to the next segment/fold without error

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
`total_pnl_pct` regardless of `fitness_metric`. The shape MUST be a subset
of the full Fase 6B `wfo` contract (`docs/PASO6_ROBUSTNESS_PLAN.md` §8) so
later slices can extend it without a breaking rewrite. Any numeric field
MUST follow `contracts.py`'s existing numpy-to-python cast rule before JSON
serialization.
(Fixed-param baseline: `dsr` was always hardcoded `null` and `FoldResult`
had no `params` field; the 6B-full extension adds both.)

#### Scenario: wfo.json contains all required per-fold fields

- GIVEN a completed 3-fold WFO run with all fidelity guards passing
- WHEN `wfo.json` is written
- THEN it contains exactly 3 entries in `folds`, each with non-null
  `is_metrics`, `oos_metrics`, and a computed `decay_pct`

#### Scenario: dsr is explicitly null in a fixed-param spike

- GIVEN any completed WFO run produced by this spike (no Optuna trials)
- WHEN `wfo.json` is inspected
- THEN the top-level `dsr` field is present and its value is `null`

#### Scenario: Verdict is PASS when OOS survives decay threshold

- GIVEN `oos_profitable_count >= 2` (out of 3 folds) and the median of
  per-fold `decay_pct` is greater than `-40%`
- WHEN the verdict is computed
- THEN `verdict == "PASS"`

#### Scenario: Verdict is WARNING at moderate decay

- GIVEN the median of per-fold `decay_pct` is less than or equal to `-40%`
  but greater than `-60%` (with `oos_profitable_count` not meeting the PASS
  threshold, or decay in the warning band)
- WHEN the verdict is computed
- THEN `verdict == "WARNING"`

#### Scenario: Verdict is FAIL otherwise

- GIVEN `oos_profitable_count < 2` and/or median `decay_pct <= -60%`
- WHEN the verdict is computed
- THEN `verdict == "FAIL"`

#### Scenario: Numeric fields are JSON-safe

- GIVEN any metric value computed as a numpy scalar type
- WHEN it is written into `wfo.json`
- THEN it is cast to a native Python type using the same rule
  `contracts.py` already applies, so the file is valid JSON with no numpy
  type leakage

#### Scenario: dsr is real when --optimize is used

- GIVEN a completed `--optimize` WFO run where a fold's Optuna study
  completed 12 trials (some pruned/errored)
- WHEN `wfo.json` is written
- THEN that fold's `dsr` is computed via `run_dsr` using only the count of
  **successfully completed** trials as `n_trials`

#### Scenario: fitness_metric may diverge from decay_metric

- GIVEN a `--optimize` run with `--fitness-metric calmar_ratio`
- WHEN `wfo.json` is written
- THEN `fitness_metric == "calmar_ratio"` while `decay_pct` is still computed
  from `total_pnl_pct`

---

### Requirement: WFO CLI with Runaway-Cost Guard

`scripts/run_wfo_nautilus.py` MUST accept `--strategy`, `--from`, `--to`,
`--k-folds` (default 3), IS/OOS/purge/embargo day-count overrides,
`--dry-run`, plus `--optimize`, `--n-trials N`, `--fitness-metric` (default
`sharpe_ratio`), and `--min-trades`. Before launching any replay subprocess,
it MUST print the fold plan and an estimated wall-time, and MUST require
explicit confirmation unless `--dry-run` is passed. Each per-segment
subprocess MUST be given a timeout scaled to that segment's day-count. When
`--optimize` is set, the printed wall-time estimate MUST include
`n_trials × IS_cost` per fold (summed across folds) in addition to the
existing OOS cost, before any subprocess is launched.

#### Scenario: Dry-run prints the plan without launching replays

- GIVEN `run_wfo_nautilus.py` is invoked with `--dry-run`
- WHEN the command runs
- THEN it prints the fold plan (IS/OOS ranges per fold) and the estimated
  wall-time
- AND no subprocess replay is launched

#### Scenario: Non-dry-run requires confirmation before launching

- GIVEN `run_wfo_nautilus.py` is invoked without `--dry-run`
- WHEN the command reaches the point of launching replay subprocesses
- THEN it has printed the fold plan and estimated wall-time and obtained
  explicit confirmation before the first subprocess is started

#### Scenario: Segment timeout scales with day-count

- GIVEN two segments with different day-counts (e.g. a 5-day OOS segment
  and a 10-day IS segment)
- WHEN their subprocess timeouts are computed
- THEN the longer segment receives a proportionally longer timeout than the
  shorter segment (not a single fixed constant for all segments)

#### Scenario: Optimize dry-run estimate includes trial cost

- GIVEN `run_wfo_nautilus.py --optimize --n-trials 30 --k-folds 3 --dry-run`
- WHEN the command runs
- THEN the printed estimate includes `30 × IS_cost` per fold (not just one
  IS replay) summed across all 3 folds, plus OOS cost, and no subprocess
  is launched

---

### Requirement: Module Isolation and No New Dependencies

The `wfo/` module MUST import only from
`backend_nautilus/analysis/{contracts,loader}`, the Python standard
library, and — for `backend_nautilus/analysis/wfo/optimizer.py` only —
`optuna` (pinned `==4.9.0` in `requirements-nautilus.txt`). No other file in
`wfo/` MUST import `optuna` or any other new third-party dependency. It
MUST NOT modify `run_backtest_nautilus.py::main()` into an importable
callable.

#### Scenario: Optuna import confined to optimizer.py

- GIVEN the `backend_nautilus/analysis/wfo/` package
- WHEN its source files are inspected for imports
- THEN only `optimizer.py` imports `optuna`
- AND no other file in the package imports `optuna` or any other package
  absent from the project's pre-6B dependency set

#### Scenario: main() remains subprocess-only

- GIVEN `scripts/run_backtest_nautilus.py`
- WHEN this change is applied
- THEN `main()` still exits via `sys.exit` calls as before and is not
  imported as a callable by any file under
  `backend_nautilus/analysis/wfo/` or `scripts/run_wfo_nautilus.py`

---

### Requirement: Testable Fidelity and Determinism Guards Without Full-Cost Runs

Fidelity-guard and determinism tests MUST exercise the fold-generation math
and the orchestrator's subprocess-construction/read-back logic using
mocked subprocess calls (asserting constructed argv and simulating
`metrics.json` read-back), not a real multi-hour multi-fold replay. A short
smoke test (mocked, or at most 1-2 real replay days) MUST keep the change's
test suite fast enough for normal CI. The full ~2-hour real 3-fold run is
documented as a manual one-off, not a CI test.

#### Scenario: Fidelity tests use mocked subprocess, not real replays

- GIVEN the test suite for `wfo/fold_runner.py`
- WHEN the argv-construction and read-back-guard tests run
- THEN they mock `subprocess.run` (or equivalent) and simulate
  `metrics.json` contents in-memory, completing in seconds, with no real
  Nautilus replay executed

#### Scenario: CI test suite stays fast

- GIVEN the full test suite added for this change
- WHEN it is run as part of normal CI/local `pytest`
- THEN it completes without launching the real ~2-hour, 3-fold,
  10-IS/5-OOS-day replay run

#### Scenario: Real full-cost run is a documented manual step

- GIVEN the real 3-fold WFO run against
  `--from 2026-02-13 --to 2026-05-31 --k-folds 3` for a chosen strategy
- WHEN it is executed
- THEN it is run manually (not by CI) and its measured wall-cost and
  resulting `verdict` are recorded as part of closing this change

---

### Requirement: Scenario-Level Test Coverage

The implementation MUST include scenario-level tests covering fold
determinism/purge-embargo correctness (B1), fidelity-guard argv
construction and read-back hard-fail behavior (B2), report contract shape
and verdict thresholds (B3), and CLI dry-run/confirmation/timeout-scaling
behavior (B4).

#### Scenario: All tests pass

- GIVEN the implementation is complete
- WHEN the `wfo/` module's test suite runs
- THEN all scenario tests pass with no regressions in the existing
  `backend_nautilus/tests` suite (in particular no regression in
  `backend_nautilus/analysis/loader.py` / `contracts.py`-dependent tests)

---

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
