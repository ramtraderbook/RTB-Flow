# Nautilus Benchmark Harness Specification

## Purpose

Define the reproducible benchmark harness for measuring Nautilus cache screening performance.
Governs `scripts/benchmark_nautilus_cache.py` and the policy for recording stable performance targets.

## Requirements

### Requirement: Benchmark Matrix Coverage

The benchmark harness MUST measure wall-time for the standard evaluation matrix:
`1 strat × 1d`, `1 strat × 30d`, `10 strats × 30d`, and `100 strats × range`, plus
speedup-vs-fresh-Nautilus-replay for each cell where data is available.

#### Scenario: All matrix cells are measured and reported

- GIVEN the benchmark harness is invoked with all required cache data present
- WHEN the full matrix run completes
- THEN wall-time in seconds is reported for each cell: 1×1d, 1×30d, 10×30d, 100×range
- AND speedup-vs-fresh-replay is reported for each measured cell

#### Scenario: Missing cache data is reported cleanly

- GIVEN a matrix cell requires a date range not present in the Nautilus cache
- WHEN the harness encounters the missing range
- THEN it reports the specific missing cell with a clear message and skips it
- AND remaining cells that have data are still measured and reported

#### Scenario: Speedup is measured against fresh Nautilus replay

- GIVEN the harness completes at least the 1×1d and 10×30d cells
- WHEN speedup is computed
- THEN speedup-vs-fresh-replay is measured by running the equivalent fresh Nautilus replay for each baseline cell
- AND the speedup ratio is reported alongside absolute wall-times

### Requirement: Reproducible Report with Machine Metadata

The harness MUST produce a report including machine metadata (CPU/hardware identifier, OS, Python version,
`nautilus_trader` version) alongside per-scenario wall-time and speedup values, so results are
machine-contextual and not portable SLAs.

#### Scenario: Report includes required metadata fields

- GIVEN a completed benchmark run
- WHEN the report is inspected
- THEN it MUST include: CPU or hardware identifier, OS name/version, Python version, and `nautilus_trader` version
- AND each scenario entry MUST include: scenario label, wall-time in seconds, and speedup ratio

#### Scenario: Targets come from real measurements, not invented constants

- GIVEN the benchmark harness produces results for the first time on a machine
- WHEN those targets are recorded in `docs/NAUTILUS_BACKTESTER_USAGE.md`
- THEN the recorded targets MUST come from actual measured output, not pre-committed constants
- AND prior to the first real measurement, documentation MUST NOT state elapsed-time targets

### Requirement: Nautilus Venv Execution

The benchmark harness and all batch-evaluation tests MUST be invoked using the Nautilus virtual
environment Python (`C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe`).
Default system Python MUST NOT be used, as it lacks `nautilus_trader`.

#### Scenario: Harness invoked with Nautilus venv python

- GIVEN the benchmark harness is invoked
- WHEN the active Python interpreter is checked at startup
- THEN the active interpreter is the Nautilus venv python
- AND the harness MUST fail with an explicit error if `nautilus_trader` is not importable

#### Scenario: CI or test documentation references the correct python

- GIVEN benchmark commands are documented or scripted for CI
- WHEN the command is inspected
- THEN it MUST explicitly reference the Nautilus venv python path
- AND it MUST NOT assume a system-level `python` resolves to the Nautilus venv

### Requirement: Single-Process Sequential Execution

The benchmark harness first slice MUST run all batch evaluations in a single process without
`multiprocessing.Pool`. This avoids Windows `spawn` instability and keeps the baseline reproducible.

#### Scenario: Harness runs without multiprocessing

- GIVEN the benchmark harness is executed on Windows
- WHEN the execution model is inspected
- THEN all strategy evaluations within a batch cell run sequentially in a single process
- AND no `multiprocessing.Pool` or subprocess spawning is used for the batch loop

### Requirement: Finalists Require Fresh Nautilus Replay (Output Boundary)

The benchmark harness output and any documentation referencing its results MUST clearly state that
screened candidates require fresh Nautilus replay before being treated as validated strategies.

#### Scenario: Harness output is reviewed for classification labeling

- GIVEN the harness completes a batch screening measurement
- WHEN its console output or generated report is read
- THEN the output MUST state that batch results are `SCREENING` class
- AND it MUST state that fresh Nautilus replay is required before treating any candidate as validated
- AND it MUST NOT describe cache-backed metrics as validation-grade or final edge proof
