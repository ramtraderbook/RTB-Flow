# Campaign Gate Contract Specification

## Purpose

Every evaluation gate (`CRIBADO_PASSED` through `APPROVED_FOR_REAL`) is a
read-only consumer of an artifact that an EXISTING CLI already produces —
this capability defines zero new computation, only the uniform shape a
gate returns, how it tells an engine crash apart from a candidate that
genuinely failed, the exact artifact/verdict-field mapping per stage, and
the content-binding rule that ties every downstream artifact back to the
`MINTED` YAML's hash. This is a NEW capability — full spec, no prior
behavior to modify.

## Requirements

### Requirement: Uniform Gate Result Shape

Every gate function MUST return a `GateResult` with exactly these fields:
`gate_id` (identifies which gate produced it), `artifact_path` (the file
the gate read), `artifact_sha256` (content hash of that file as read),
`verdict`, and `details` (a structured, gate-specific payload — raw
metric values, threshold comparisons, or the parsed error). `verdict` MUST
be one of exactly four values: `PASS`, `FAIL`, `INCONCLUSIVE`,
`ENGINE_ERROR`. No gate function may return any other shape or add a
fifth verdict value.

#### Scenario: Every gate returns the same four-field-plus-verdict shape

- GIVEN any of the evaluation gate functions (Cribado, Replay, WFO,
  robustness, scenarios, latency, OOS)
- WHEN it completes a run
- THEN its return value has `gate_id`, `artifact_path`, `artifact_sha256`,
  `verdict`, and `details`, and `verdict` is one of `PASS`/`FAIL`/
  `INCONCLUSIVE`/`ENGINE_ERROR`

### Requirement: Exit Code Alone Is Never Trusted As A Verdict Signal

No gate function may treat a subprocess exit code of `0` as sufficient
evidence of `PASS`. Every gate MUST parse the artifact file itself and
read its verdict field. This is unconditional for `run_backtest_nautilus.py`
(Replay/Cribado gates) and `run_robustness.py` (robustness gate), which
have NO exit-code-to-verdict mapping at all (`run_backtest_nautilus.py`
always exits 0 except pre-flight argument errors; `run_robustness.py`
exits `0` for "ran" and `1` for "any error", neither carrying verdict
semantics). For CLIs that DO carry exit-code semantics
(`run_scenarios_nautilus.py`, `run_wfo_nautilus.py`,
`latency_stress_sweep.py`), the exit code MAY corroborate but the parsed
artifact remains the authoritative source; a disagreement between exit
code and artifact content MUST be treated as `ENGINE_ERROR`, never
silently resolved in favor of either signal.

#### Scenario: Exit code 0 with an unparseable Replay artifact is
  `ENGINE_ERROR`, not `PASS`

- GIVEN `run_backtest_nautilus.py` exits `0` but its `metrics.json` is
  missing or fails to parse
- WHEN the Replay gate evaluates the run
- THEN it returns `verdict=ENGINE_ERROR`, never `PASS`

#### Scenario: `run_robustness.py` exit code 0 never implies a verdict

- GIVEN `run_robustness.py` exits `0` and writes a valid `robustness.json`
  with no verdict field
- WHEN the robustness gate evaluates the run
- THEN its verdict is computed EXCLUSIVELY from the configured threshold
  logic over the statistics in `robustness.json` (see the Sensitivity
  Threshold Configuration requirement below) — the exit code contributes
  nothing to the verdict

#### Scenario: Exit-code/artifact disagreement on a code-carrying CLI is
  `ENGINE_ERROR`

- GIVEN `run_wfo_nautilus.py` exits with a code implying `PASS` but
  `wfo.json`'s own `verdict` field reads `FAIL`, or `wfo.json` is missing
  entirely despite exit `0`
- WHEN the WFO gate evaluates the run
- THEN it returns `verdict=ENGINE_ERROR` rather than trusting either
  signal alone

### Requirement: `ENGINE_ERROR` Never Rejects A Candidate Or Consumes
  Budget

An `ENGINE_ERROR` verdict MUST NOT trigger any `transition()` call — the
candidate stays at its current state, is not moved to `CANDIDATE_REJECTED`,
and no campaign budget/attempt counter is decremented. Only a genuine
`FAIL` verdict (a real artifact with a real failing verdict field) may
drive a rejection.

#### Scenario: A crashed backtest leaves the candidate exactly where it
  was

- GIVEN a candidate at `MINTED` whose Cribado gate invocation crashes
  before writing `metrics.json`
- WHEN the gate returns `ENGINE_ERROR`
- THEN the candidate's persisted state remains `MINTED`, no
  `transition_log` row is written, and no attempt/budget counter changes

### Requirement: Per-Stage Artifact And Verdict-Field Mapping

Each gate MUST read exactly the artifact and field(s) below, with no
substitute source:

- **`CRIBADO_PASSED`**: `metrics.json["result_class"]` from a cache-mode
  (`--use-nautilus-cache`) run, combined with evidence that at least one
  signal was generated. `PASS` requires `result_class == "SCREENING"` plus
  signals present. The run's PnL/WR fields MUST NOT be read by this gate
  under any circumstance (repo-wide rule: Cribado PnL/WR is never trusted).
- **`REPLAY_PASSED`**: `metrics.json["result_class"]` from a fresh Replay
  Nautilus run (`nautilus_trade_fill`, no cache flags) over the frozen IS
  window. `PASS` requires `result_class == "VALIDATED"`.
- **`WFO_PASSED`**: `wfo.json`'s `verdict` field. `PASS` requires
  `verdict == "PASS"`. `verdict == "WARNING"` is `PASS` ONLY when the
  campaign's configuration explicitly opts in (mirroring the existing
  scenarios `CAUTION` opt-in mechanism); without that opt-in, `WARNING`
  maps to `INCONCLUSIVE`. `verdict == "FAIL"` maps to `FAIL`.
- **`SENSITIVITY_PASSED`**: `robustness.json`'s bootstrap CI, Monte Carlo
  p-value, DSR, and PBO statistics, evaluated against the campaign's
  configured threshold set (see the dedicated requirement below —
  `robustness.json` carries no pre-existing verdict field; this gate
  DEFINES the verdict logic, not new statistics).
- **`SCENARIOS_PASSED`**: `scenarios.json`'s `promotion_gate` field.
  `PASS` requires `promotion_gate == "ROBUST"`, or `"CAUTION"` with
  explicit campaign opt-in — the exact semantics of
  `robustness_gate.py::check_robustness_receipt`, reused rather than
  re-implemented.
- **`LATENCY_PASSED`**: the `latency_stress_sweep.py` receipt artifact,
  parsed the same way `_check_latency_receipt` (Step 2b) parses it. `PASS`
  requires the receipt's own PASS semantics; `INCONCLUSIVE` and `FAIL`
  map through unchanged.
- **`OOS_PASSED`**: `metrics.json["result_class"]` from a fresh Replay
  Nautilus run over the frozen OOS window. `PASS` requires
  `result_class == "VALIDATED"`. Governed jointly with
  `campaign-oos-onelook`'s single-use rule.
- **`APPROVED_FOR_PAPER`**: an aggregate that invokes the SAME underlying
  checks `run_live_nautilus.py` already enforces before paper/testnet-exec
  — `_check_latency_receipt` and `_check_robustness_receipt` (or their
  underlying pure functions) — never a re-implementation or a parallel
  copy of that logic.
- **`PAPER_PASSED`** and **`TESTNET_PASSED`**: see the dedicated
  requirement below — their artifact-consumption contract is declared
  conservatively and flagged as an open item, not invented.

#### Scenario: Cribado gate never reads PnL/WR

- GIVEN a Cribado-mode `metrics.json` with `result_class=SCREENING`,
  signals present, and an attractive-looking (but per-project-rule
  untrustworthy) PnL figure
- WHEN the Cribado gate evaluates it
- THEN its `GateResult.details` MUST NOT include that PnL/WR as a
  pass/fail input — the verdict derives only from `result_class` and
  signal presence

#### Scenario: WFO `WARNING` without opt-in is `INCONCLUSIVE`

- GIVEN `wfo.json` with `verdict="WARNING"` and a campaign whose
  configuration has NOT opted into accepting WFO warnings
- WHEN the WFO gate evaluates it
- THEN `GateResult.verdict == INCONCLUSIVE`

#### Scenario: WFO `WARNING` with explicit opt-in is `PASS`

- GIVEN the same `wfo.json` and a campaign configuration that explicitly
  opts into accepting WFO warnings
- WHEN the WFO gate evaluates it
- THEN `GateResult.verdict == PASS`, and `details` records that the
  opt-in was exercised

#### Scenario: Scenarios gate mirrors `check_robustness_receipt` exactly

- GIVEN a `scenarios.json` with `promotion_gate="CAUTION"` and a campaign
  configuration with explicit opt-in, matching a fixture already accepted
  by `robustness_gate.py::check_robustness_receipt`
- WHEN the scenarios gate evaluates it
- THEN its verdict agrees with what `check_robustness_receipt` would
  return for the identical artifact

#### Scenario: `APPROVED_FOR_PAPER` invokes the live launcher's own checks

- GIVEN a candidate with passing latency and robustness receipts
- WHEN the `APPROVED_FOR_PAPER` gate evaluates it
- THEN it calls `_check_latency_receipt` and `_check_robustness_receipt`
  (or their underlying pure functions) directly — it does not duplicate
  their logic or reach a different verdict than `run_live_nautilus.py`
  would for the same receipts

### Requirement: Sensitivity Threshold Configuration Is Explicit,
  Fail-Closed When Unset

The system MUST expose the `SENSITIVITY_PASSED` verdict logic as
CONFIGURATION — a named set of criteria (bootstrap CI bound, Monte Carlo
p-value bound, DSR bound, PBO bound), each independently PASS/FAIL/
INCONCLUSIVE against `robustness.json`'s computed statistics. This spec
MUST NOT hardcode numeric threshold values (they are not yet calibrated
with the owner). If the campaign's threshold configuration is absent, or
incomplete for any criterion the gate is required to evaluate, the gate
MUST refuse to render a verdict — it MUST NOT default to any implicit
threshold, MUST NOT interpret "no threshold" as "pass," and MUST NOT
silently skip an unconfigured criterion.

#### Scenario: Missing threshold configuration refuses to render a verdict

- GIVEN a campaign with no sensitivity threshold configuration set
- WHEN the `SENSITIVITY_PASSED` gate is invoked
- THEN it refuses (raises a configuration error) rather than returning any
  of `PASS`/`FAIL`/`INCONCLUSIVE`

#### Scenario: Partially-configured thresholds refuse rather than skip

- GIVEN a campaign whose threshold configuration sets the bootstrap CI
  and DSR bounds but omits the PBO bound
- WHEN the `SENSITIVITY_PASSED` gate is invoked
- THEN it refuses rather than silently evaluating only the configured
  criteria

#### Scenario: Fully-configured thresholds produce a deterministic verdict

- GIVEN a campaign with all four criteria configured and a
  `robustness.json` whose statistics are known relative to those bounds
- WHEN the gate is invoked twice with the same inputs
- THEN both invocations return the identical verdict and identical
  `details` breakdown per criterion

### Requirement: Content-Binding Via `strategy_yaml_sha256`

Every gate downstream of `MINTED` MUST verify that the artifact it is
about to accept was produced against the SAME YAML content as the
candidate's minted hash, using the SAME mechanism `scenarios.json`'s
`meta.strategy_yaml_sha256` / `robustness_gate.py` already use — never a
new hashing scheme. A mismatch MUST refuse the artifact outright.

#### Scenario: Matching hash accepts the artifact

- GIVEN a `scenarios.json` whose `meta.strategy_yaml_sha256` equals the
  candidate's minted YAML hash
- WHEN the scenarios gate evaluates it
- THEN the artifact is accepted and evaluation proceeds

#### Scenario: Mismatched hash refuses the artifact

- GIVEN a `scenarios.json` whose `meta.strategy_yaml_sha256` does NOT
  equal the candidate's minted YAML hash (e.g. it was produced against a
  different or edited YAML)
- WHEN the scenarios gate evaluates it
- THEN it refuses with `ContentMismatchError` and does not transition the
  candidate under any verdict

#### Scenario: Artifact with no embedded hash is refused, not assumed
  matching

- GIVEN an artifact whose envelope lacks a `strategy_yaml_sha256` field
  entirely
- WHEN any downstream-of-`MINTED` gate evaluates it
- THEN it refuses with `ContentMismatchError` rather than assuming the
  artifact belongs to the current candidate

### Requirement: Refusal To Render When A Persisted Aggregate Disagrees
  With The Recorded Verdict

If a gate (or any read of a gate's prior result) finds that a currently
persisted aggregate value (e.g. a cached summary, a re-derived statistic)
disagrees with the `verdict` already recorded in `transition_log` for that
state, the gate MUST refuse to render/re-present a result rather than
silently reconciling the two or preferring one over the other.

#### Scenario: Re-derived aggregate disagrees with the logged verdict

- GIVEN a candidate whose `transition_log` records `SCENARIOS_PASSED` with
  `promotion_gate=ROBUST`, but a fresh read of the same `scenarios.json`
  on disk now shows `promotion_gate=CAUTION` (the file was regenerated
  out of band)
- WHEN the scenarios gate's read path is asked to render that candidate's
  status
- THEN it refuses to render a consistent-looking status and surfaces the
  disagreement explicitly, rather than picking either value

### Requirement: `PAPER_PASSED` And `TESTNET_PASSED` Artifact Contracts
  Are Declared Conservatively, Not Invented

Per exploration.md, the exact consumption contract for paper-parity
evidence and `logs/mainnet_evidence.json` (via
`scripts/derive_mainnet_evidence.py`) was NOT audited to the same depth as
the backtest/WFO/scenarios artifacts. This capability MUST NOT invent a
shape for either gate's input beyond what is already documented:
`TESTNET_PASSED` MUST consume `logs/mainnet_evidence.json` sessions
filtered by `MAINNET_EVIDENCE_MAX_AGE_DAYS` recency and compared against
`MAINNET_MIN_TESTNET_SESSIONS`, mirroring `validate_mainnet_evidence`'s
existing semantics. `PAPER_PASSED` MUST consume the existing paper-parity
gate mechanism (ladder Step 3) without duplicating it. Where the exact
field-level shape of either artifact's consumption is not yet confirmed,
the gate function MUST fail closed (refuse to render a verdict) rather
than guess at an unconfirmed field, and the open contract MUST remain
explicitly flagged for design-phase confirmation before implementation.

#### Scenario: `TESTNET_PASSED` mirrors `validate_mainnet_evidence`
  recency and count semantics

- GIVEN a `mainnet_evidence.json` with sessions both inside and outside
  `MAINNET_EVIDENCE_MAX_AGE_DAYS`, and a configured
  `MAINNET_MIN_TESTNET_SESSIONS`
- WHEN the `TESTNET_PASSED` gate evaluates it
- THEN only recency-qualifying sessions count toward the threshold,
  matching `validate_mainnet_evidence`'s existing behavior exactly

#### Scenario: Unconfirmed artifact field is never guessed

- GIVEN a `PAPER_PASSED` or `TESTNET_PASSED` gate encountering an artifact
  field whose consumption contract was not confirmed during design
- WHEN the gate would need that field to render a verdict
- THEN it refuses to render a verdict rather than inferring the field's
  meaning
