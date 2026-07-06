# Stress Scenarios Specification

## Purpose

Reruns a `VALIDATED` strategy's baseline backtest under adverse execution
conditions (fee-shock, slippage-×5) and compares each stressed replay against
the clean baseline, producing a robustness verdict (`ROBUST` / `CAUTION` /
`REJECT`) as a pre-paper promotion check. Reuses the fold_runner guarded seam;
does not touch aggTrades, signals, or the generator_routes promotion path.

## Requirements

### Requirement: Scenario configuration

The system MUST define a `ScenarioSpec` for each adverse scenario as a
parameter multiplier applied to the baseline replay, not a data or signal
change.

#### Scenario: Fee-shock spec

- GIVEN a baseline strategy/window with configured `--fees-pct`
  (and `--maker-fees-pct` where applicable)
- WHEN the fee-shock `ScenarioSpec` is built
- THEN it MUST carry a fee multiplier applied only to `--fees-pct`
  (and `--maker-fees-pct`), leaving all other replay parameters identical
  to baseline

#### Scenario: Slippage-×5 spec

- GIVEN a baseline strategy/window with configured `--slippage-pct`
- WHEN the slippage `ScenarioSpec` is built with default multiplier 5
- THEN it MUST carry a slippage multiplier applied only to `--slippage-pct`,
  leaving all other replay parameters identical to baseline

### Requirement: Guarded rerun

The runner MUST execute exactly one fresh Nautilus replay per scenario via a
guarded argv builder that reuses `fold_runner`'s two fidelity guardrails
verbatim.

#### Scenario: Argv guard enforced

- GIVEN a scenario with a fee or slippage multiplier
- WHEN the runner builds the replay argv
- THEN the argv MUST always include `--execution-mode nautilus_trade_fill`
  and `--mode precise`
- AND the argv MUST NEVER include `--use-nautilus-cache`
- AND only the multiplied fee/slippage parameters MUST differ from baseline

#### Scenario: Read-back guard rejects stale metrics

- GIVEN a completed replay subprocess for a scenario
- WHEN the runner reads back the produced `metrics.json`
- THEN it MUST raise `ScenarioError` if `execution_mode != "nautilus_trade_fill"`
- AND it MUST raise `ScenarioError` if `validation_status != "VALIDATED"`
- AND it MUST raise `ScenarioError` if the strategy name or date window in the
  metrics does not match the requested rerun

#### Scenario: Argv guard rejects forbidden flag

- GIVEN a hypothetical argv construction path that would inject
  `--use-nautilus-cache`
- WHEN the runner validates the argv before launching the subprocess
- THEN it MUST raise `ScenarioError` and MUST NOT launch the subprocess

### Requirement: Baseline comparison and per-scenario pass/fail

The system MUST collect baseline and stressed metrics via `load_run` and
compute a per-scenario degradation and pass/fail outcome.

#### Scenario: Scenario passes

- GIVEN a baseline replay with positive `total_pnl_pct` and a stressed replay
  for the same scenario
- WHEN the stressed `total_pnl_pct` stays positive (no sign flip)
- AND the stressed `total_pnl_pct` retains at least 50% of the baseline value
  (default threshold)
- THEN the scenario MUST be marked `passed = true`

#### Scenario: Scenario fails on sign flip

- GIVEN a baseline replay with positive `total_pnl_pct`
- WHEN the stressed replay's `total_pnl_pct` is zero or negative
- THEN the scenario MUST be marked `passed = false` regardless of retention

#### Scenario: Scenario fails on insufficient retention

- GIVEN a baseline replay with positive `total_pnl_pct`
- WHEN the stressed replay's `total_pnl_pct` stays positive but retains less
  than 50% of the baseline value
- THEN the scenario MUST be marked `passed = false`

#### Scenario: Non-positive baseline is inconclusive

- GIVEN a baseline replay with zero trades or non-positive `total_pnl_pct`
- WHEN the runner evaluates any scenario against this baseline
- THEN the overall result MUST be `INCONCLUSIVE`, not a pass or fail verdict

### Requirement: Fail-closed non-VALIDATED cells

A stressed cell that fails the read-back guard MUST never be averaged into
the verdict computation.

#### Scenario: Non-VALIDATED cell surfaced and excluded

- GIVEN a stressed replay whose read-back guard raises `ScenarioError`
- WHEN the runner assembles the overall report
- THEN that scenario MUST be surfaced as a failed/errored cell in the report
- AND it MUST NOT be included in any average or aggregate degradation
  computation feeding the verdict

### Requirement: Three-way promotion verdict

The system MUST map per-scenario pass/fail outcomes to an overall
`promotion_gate` verdict of `ROBUST`, `CAUTION`, or `REJECT`.

#### Scenario: All scenarios pass yields ROBUST

- GIVEN all configured scenarios are marked `passed = true`
- WHEN the report computes `promotion_gate`
- THEN it MUST set `promotion_gate = "ROBUST"`

#### Scenario: Any hard fail or sign flip yields REJECT

- GIVEN at least one scenario is marked `passed = false` due to a sign flip,
  OR at least one stressed cell fails closed (non-VALIDATED)
- WHEN the report computes `promotion_gate`
- THEN it MUST set `promotion_gate = "REJECT"`

#### Scenario: Partial retention failure without sign flip yields CAUTION

- GIVEN no scenario has a sign flip or a fail-closed cell
- AND at least one scenario is marked `passed = false` due to retention below
  threshold
- WHEN the report computes `promotion_gate`
- THEN it MUST set `promotion_gate = "CAUTION"`

### Requirement: Scenario report contract

The system MUST produce a `ScenarioReport` with a stable schema and
deterministic serialization.

#### Scenario: Report structure

- GIVEN a completed scenario run (baseline + N scenarios)
- WHEN `build_report` assembles the output
- THEN it MUST include `schema_version`, run identity (strategy, window),
  a list of `ScenarioResult` entries (name, multiplier, baseline_metrics,
  stressed_metrics, degradation_pct, passed), `passed`/`failed` counts, and
  `promotion_gate`

#### Scenario: Determinism and numpy casting

- GIVEN identical inputs (same strategy, window, and mocked replay outputs)
- WHEN `build_report` is called twice
- THEN the output MUST be byte-identical
- AND all numpy scalar types MUST be cast to native Python types before
  serialization

### Requirement: CLI entry point

The system MUST provide `scripts/run_scenarios_nautilus.py` mirroring the
Step 2b (`latency_stress_sweep.py`) and WFO runner UX.

#### Scenario: Dry-run shows plan without executing

- GIVEN a `--strategy`, `--from`, `--to`, and `--dry-run` flag
- WHEN the CLI is invoked
- THEN it MUST print the planned scenarios and estimated wall-time
- AND it MUST NOT launch any replay subprocess

#### Scenario: Confirmation gate before real replays

- GIVEN a non-dry-run invocation
- WHEN the CLI has computed the wall-time estimate
- THEN it MUST require explicit user confirmation before launching replays
- AND upon completion it MUST write `scenarios.json` and a summary report

### Requirement: Ladder documentation (doc-only)

`docs/STRATEGY_PROMOTION_WORKFLOW.md` MUST document the stress-scenario check
as a pre-paper gate without introducing server-side enforcement.

#### Scenario: Ladder doc updated, no server enforcement

- GIVEN the stress-scenario CLI and report exist
- WHEN the promotion ladder documentation is updated
- THEN it MUST describe the scenario step as a required manual pre-paper
  check, consistent with the Step 2b latency documentation
- AND `generator_routes.py` (`_classify_result`, `save_strategy_to_production`,
  `record_fresh_promotion`) MUST NOT be modified by this change

### Requirement: Module isolation and test isolation

The `scenarios` module MUST depend only on existing analysis modules and
stdlib, and tests MUST NOT pollute the `results/` directory.

#### Scenario: Restricted imports

- GIVEN the `backend_nautilus/analysis/scenarios/` module
- WHEN its imports are inspected
- THEN it MUST import only from `backend_nautilus.analysis.contracts`,
  `backend_nautilus.analysis.loader`, `backend_nautilus.analysis.wfo.fold_runner`,
  and the Python standard library
- AND it MUST NOT introduce any new third-party dependency

#### Scenario: Tests mock subprocess and isolate output

- GIVEN a test exercising `runner.py`
- WHEN the test simulates a replay
- THEN it MUST mock the subprocess call instead of launching a real
  `run_backtest_nautilus.py` process
- AND it MUST write any output files under `tmp_path`, never under the
  real `results/` directory

#### Scenario: Explicit error raising

- GIVEN any fidelity or configuration violation (argv guard, read-back guard,
  or invalid scenario config)
- WHEN the violation is detected
- THEN the code MUST raise an explicit `ScenarioError`
- AND MUST NOT rely on a bare `assert` statement
