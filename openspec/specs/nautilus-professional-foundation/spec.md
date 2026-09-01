# Spec: Nautilus Professional Backtester Foundation

## ADDED Requirements

### Requirement: Truthful Nautilus Migration Status

Documentation MUST distinguish `nautilus_l2_fill` as implemented only in the explicit backtest replay lane, always `EXPERIMENTAL`, and not promotion evidence. It MUST identify raw-L2 discontinuities, segment exclusions, and the still-supported trade-fill and compat lanes.
(Previously: documentation said L2 was blocked until modeling existed.)

#### Scenario: Status matrix is current
- GIVEN a reader opens migration documentation
- WHEN status is inspected
- THEN L2 is marked backtest-only/EXPERIMENTAL and compat/native trade-fill remain available.

#### Scenario: Sensitivity evidence is not promoted
- GIVEN L2 results are documented
- WHEN a reader evaluates their use
- THEN docs state they cannot validate or promote an edge.
### Requirement: Fidelity Gate Summary Environment Metadata

`run_fidelity_gates.py` MUST write enough environment metadata to determine whether the summary came from a Nautilus-capable Python environment.

#### Scenario: Successful gate summary records environment metadata

Given `run_fidelity_gates.py` is executed
When it writes `fidelity_gates_summary.json`
Then the summary MUST include `python_executable`
And it MUST include `python_version`
And it MUST include `nautilus_trader_available`
And it MUST include `generated_at_utc`
And it MUST include `cwd`
And it MUST include the pytest command and return code.

#### Scenario: Nautilus version is recorded when available

Given `nautilus_trader` can be imported
When `run_fidelity_gates.py` writes the summary
Then `nautilus_trader_available` MUST be `true`
And the summary SHOULD include `nautilus_trader_version` when the package exposes a version value.

#### Scenario: Wrong Python environment is identifiable

Given `run_fidelity_gates.py` is executed under a Python environment without `nautilus_trader`
When it writes the summary
Then `nautilus_trader_available` MUST be `false`
And downstream gate status readers MUST NOT treat that summary as an authoritative failed fidelity gate.

---

### Requirement: Robust Native Gate Status Resolution

`run_backtest_nautilus.py` MUST resolve fidelity gate status defensively so stale or wrong-environment summaries cannot masquerade as valid failed gates.

#### Scenario: Missing summary is untested

Given `fidelity_gates_summary.json` does not exist
When `get_gate_status()` is called
Then it MUST return `gate_status = "untested"`
And it MUST include the expected untested gates.

#### Scenario: Invalid JSON summary is untested

Given `fidelity_gates_summary.json` exists but cannot be parsed
When `get_gate_status()` is called
Then it MUST return `gate_status = "untested"`
And it MUST include an error field describing the parse problem.

#### Scenario: Wrong-environment summary is untested with warning

Given `fidelity_gates_summary.json` says gates failed
And the summary has `nautilus_trader_available = false`
When `get_gate_status()` is called
Then it MUST return `gate_status = "untested"`
And it MUST NOT return those failed gates as authoritative blockers
And it SHOULD include a warning explaining the summary came from a non-Nautilus environment.

#### Scenario: Legacy summary without environment metadata is untested with warning

Given `fidelity_gates_summary.json` exists from an older runner
And it does not contain `nautilus_trader_available`
When `get_gate_status()` is called
Then it MUST return `gate_status = "untested"`
And it SHOULD include a warning explaining that the summary lacks environment metadata.

#### Scenario: Valid failed summary still blocks native mode

Given `fidelity_gates_summary.json` has `nautilus_trader_available = true`
And it lists failed gates
When `get_gate_status()` is called
Then it MUST return `gate_status = "failed"`
And it MUST preserve the failed gate names.

#### Scenario: Valid passed summary promotes gate status

Given `fidelity_gates_summary.json` has `nautilus_trader_available = true`
And it has `gate_status = "passed"`
And it has no failed gates
When `get_gate_status()` is called
Then it MUST return `gate_status = "passed"`.

---

### Requirement: Nautilus Result Classification

Every result MUST expose its use class. Fresh L2 replay MUST be `EXPERIMENTAL` regardless of gate outcomes; cache remains `SCREENING`; unsupported scopes are blocked; no consumer may relabel L2 as `VALIDATED`.
(Previously: unsupported `nautilus_l2_fill` was only a rejected request.)

#### Scenario: L2 classification
- GIVEN a completed L2 backtest
- WHEN metrics are written
- THEN `result_class` is `EXPERIMENTAL` with mode and provenance.

#### Scenario: API preserves class
- GIVEN backend metrics classify L2 as experimental
- WHEN the API returns results
- THEN the same class and warnings are preserved.

#### Scenario: Cache remains screening
- GIVEN any indicator-cache evaluation
- WHEN metrics are written
- THEN its class remains `SCREENING` with cache metadata.

#### Scenario: Unsupported request is explicit
- GIVEN an unsupported L2 scope is requested
- WHEN the runner rejects it
- THEN it reports the reason and never falls back.
### Requirement: API Result Metadata Passthrough

The Nautilus API MUST expose authoritative backend metadata needed by the UI to avoid ambiguous interpretation.

#### Scenario: API result includes classification and gate status

Given a Nautilus backtest run has completed
When the client calls `/api/nautilus/backtest/runs/{id}/result`
Then the response MUST include `execution_mode`
And it MUST include `result_class` or equivalent classification field
And it MUST include `validation_status` when available
And it MUST include gate/reconciliation metadata when available
And it MUST include `actor_plan` and `cache_stats` when available.

#### Scenario: API does not invent stronger validation than metrics

Given `metrics.json` labels a result as `SCREENING` or `EXPERIMENTAL`
When the API builds the result response
Then the API MUST preserve that class
And it MUST NOT relabel it as `VALIDATED`.

---

### Requirement: UI Displays Backtest Confidence Clearly

The Nautilus UI MUST render backend-provided confidence metadata clearly enough that a user can distinguish screening from validation.

#### Scenario: UI displays result class badge

Given a completed run result includes a result class
When `/nautilus` renders the metrics panel
Then the UI MUST display the result class as a visible badge or warning.

#### Scenario: UI warns on cache screening

Given a completed run result has classification `SCREENING`
When `/nautilus` renders the metrics panel
Then the UI MUST display a warning that cache results are for screening and require fresh replay validation.

#### Scenario: UI warns on experimental native result

Given a completed run result has classification `EXPERIMENTAL`
When `/nautilus` renders the metrics panel
Then the UI MUST display a warning that the result is not fully promoted for edge validation.

#### Scenario: UI preserves backend cache source

Given a completed run includes cache metadata
When `/nautilus` renders the metrics panel
Then the UI SHOULD display the cache source or cache mode when provided.

---

### Requirement: Benchmark Baseline Procedure

The project MUST document repeatable benchmark commands for evaluating Nautilus backtester speed and determinism.

#### Scenario: Benchmark commands cover fresh and native modes

Given a developer wants to measure current Nautilus performance
When they read the usage or roadmap documentation
Then they MUST find commands for bounded compat fresh replay
And bounded native fresh replay
And the fidelity gate command.

#### Scenario: Benchmark procedure avoids build step

Given the project rule forbids builds after changes
When benchmark documentation is added
Then it MUST NOT require a build command.

---

## Non-Functional Requirements

### Requirement: No Trading Logic Drift

This foundation change MUST NOT alter indicator calculations, strategy condition evaluation, order sizing, fill modeling, or exit logic except for explicit metadata/reporting and gate-status handling.

#### Scenario: Existing API tests still pass

Given the foundation change is implemented
When `python -m pytest backend_nautilus/tests/test_api_backtest.py -q` is run
Then the tests MUST pass.

#### Scenario: Fidelity gates still pass in Nautilus venv

Given the foundation change is implemented
When the Nautilus venv runs `scripts/run_fidelity_gates.py`
Then all configured fidelity gates MUST pass without skips.

### Requirement: Professional L2 Evidence Boundary

Operator-facing status MUST separate raw-data evidence, fixtures/mocks, and unverified claims; it MUST never imply exchange FIFO truth from conservative queue modeling.

#### Scenario: Queue claim is bounded
- GIVEN an L2 result includes queue-position modeling
- WHEN status is rendered
- THEN it states conservative modeling rather than exchange FIFO truth.
