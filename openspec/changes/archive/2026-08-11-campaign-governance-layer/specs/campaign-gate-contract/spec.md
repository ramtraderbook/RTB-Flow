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
- **`SENSITIVITY_PASSED`**: `robustness.json`'s DSR (Deflated Sharpe
  Ratio) statistic, evaluated against the campaign's configured DSR
  threshold (see the dedicated requirement below — `robustness.json`
  carries no pre-existing verdict field; this gate DEFINES the verdict
  logic, not new statistics). DSR is the SOLE gating input, aligned with
  the already-shipped Paso 6 Robustness UI policy
  (`frontend/src/utils/robustnessVerdict.ts::verdict()`). Bootstrap CI,
  Monte Carlo p-value, and PBO are also read from `robustness.json` and
  recorded as diagnostics in `GateResult.details`, but they never
  contribute to the verdict — see the dedicated requirement below for why.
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
  requirements below. Both consume session provenance content-bound to the
  minted candidate; `TESTNET_PASSED` never treats repository-level CI or a
  mainnet-arming aggregate as candidate evidence.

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

### Requirement: DSR Is The Sole Gating Criterion Of `SENSITIVITY_PASSED`;
  Bootstrap CI, Monte Carlo p-value, And PBO Are Diagnostics

Phase 7 (calibration of this seam) resolved the open threshold question
from the original proposal by ALIGNING with a policy the project had
already calibrated and shipped elsewhere, rather than inventing a new one:
`frontend/src/utils/robustnessVerdict.ts::verdict()` already gates the
Paso 6 Robustness UI on DSR alone (`DSR_MIN = 0.6`), after a prior
Judgment Day root fix (H4) removed PBO from that verdict entirely. The
`SENSITIVITY_PASSED` gate MUST use the SAME criterion and the SAME
threshold value, sourced from one named backend constant kept in sync with
the frontend constant by a dedicated drift test — it MUST NOT invent a
second, independently-calibrated number for the same statistic.

The system MUST expose the `SENSITIVITY_PASSED` DSR threshold as
CONFIGURATION (a `dsr_min` bound). It MUST NOT hardcode a silent default on
the configuration object itself — the caller MUST declare the value
explicitly (typically by passing the shared `DSR_MIN` constant) — and if
the campaign's threshold configuration is absent, or its `dsr_min` is
unset, the gate MUST refuse to render a verdict rather than default to any
implicit threshold or interpret "no threshold" as "pass."

The comparison MUST use the SAME direction as the frontend: `PASS` if and
only if `dsr > dsr_min` (strictly greater — the threshold value itself is
NOT a pass, mirroring `robustnessVerdict.ts`). DSR absent, `null`, `NaN`,
or otherwise non-numeric (e.g. an underlying run with `n_trades < 3`, per
`stats/dsr.py`'s own honest floor) MUST map to `INCONCLUSIVE`, never
`FAIL` — a candidate whose DSR cannot be computed is not thereby proven to
have failed, mirroring the UI's own `INSUFFICIENT` verdict and the
campaign layer's rule that `INCONCLUSIVE` never drives a transition.

Bootstrap CI (`bootstrap.pnl_ci_low`), Monte Carlo p-value
(`montecarlo.p_value`), and PBO (`overfit_stats.pbo`) MUST still be read
from `robustness.json` and recorded in `GateResult.details` as evidence —
the report and the UI already display it — but MUST NOT influence
`PASS`/`FAIL`/`INCONCLUSIVE` in any way. Each MUST be stamped with a
status value distinguishable from the gating statuses (e.g. `"DIAGNOSTIC"`)
so a consumer, and the read-path integrity re-derivation in
`campaign/reporting.py`, can tell "this never gated" from "this gated and
here is its conclusion" without needing to read this gate's source. The
reason each one is diagnostic-only, not gating, is empirically established
elsewhere in the repo and MUST be documented at the point of use, citing
the module that establishes it:

- **PBO** (`backend_nautilus/analysis/stats/pbo.py`): this is a
  `single_config_diagnostic` (an IS→OOS Sharpe degradation proxy over ONE
  already-closed strategy), not the Bailey CSCV probability of backtest
  overfitting — that requires an optimizer's multi-config trial matrix
  (Familia B), which this seam does not have. The module's own docstring
  proves this empirically: averaging over all anchor blocks re-pins the
  statistic at 0.5 (closed under complement), temporal walk-forward
  sub-sampling has std≈0.34, and the block-0 anchor this module actually
  uses has std≈0.16 and swings between 0 and 1 purely by changing which
  block is anchored. This is the same finding (H4) that already removed
  PBO from the frontend's verdict.
- **Bootstrap CI** (`backend_nautilus/analysis/stats/bootstrap.py`, G3):
  i.i.d. resampling destroys serial autocorrelation between trades: if
  real returns exhibit regime clustering or win/loss streaks, the
  resulting confidence interval is ANTI-CONSERVATIVE — narrower than the
  true uncertainty, not merely approximate.
- **Monte Carlo p-value** (`backend_nautilus/analysis/stats/montecarlo.py`):
  this permutes trade ORDER, not trade values; Sharpe is invariant to
  order, so the headline p-value characterizes the shape of the
  max-drawdown path under reordering, not whether a real edge exists.

#### Scenario: Missing threshold configuration refuses to render a verdict

- GIVEN a campaign with no sensitivity threshold configuration set
- WHEN the `SENSITIVITY_PASSED` gate is invoked
- THEN it refuses (raises a configuration error) rather than returning any
  of `PASS`/`FAIL`/`INCONCLUSIVE`

#### Scenario: Unset DSR bound refuses rather than defaulting

- GIVEN a campaign whose threshold configuration sets `dsr_min` to `None`
- WHEN the `SENSITIVITY_PASSED` gate is invoked
- THEN it refuses rather than silently assuming any implicit DSR bound

#### Scenario: DSR strictly above the bound passes; at or below rejects

- GIVEN a campaign with `dsr_min` configured and a `robustness.json` whose
  `overfit_stats.dsr` is known relative to that bound
- WHEN the gate is invoked twice with the same inputs
- THEN both invocations return the identical verdict and identical
  `details` breakdown, `PASS` requires `dsr > dsr_min` strictly, and a
  `dsr` equal to `dsr_min` is `FAIL`

#### Scenario: A failing-looking diagnostic never flips a passing DSR

- GIVEN a `robustness.json` whose `overfit_stats.dsr` passes the
  configured bound but whose `bootstrap.pnl_ci_low`, `montecarlo.p_value`,
  and `overfit_stats.pbo` would, under the PRE-Phase-7 four-criteria
  scheme, have failed their old bounds
- WHEN the `SENSITIVITY_PASSED` gate is invoked
- THEN the verdict is `PASS` — the diagnostics are recorded in `details`
  but never dominate over the gating DSR criterion

#### Scenario: Incomputable DSR is inconclusive, never a rejection

- GIVEN a `robustness.json` whose `overfit_stats.dsr` is `null` (e.g. the
  underlying run had `n_trades < 3`)
- WHEN the `SENSITIVITY_PASSED` gate is invoked
- THEN the verdict is `INCONCLUSIVE`, never `FAIL`

### Requirement: Content-Binding Via `strategy_yaml_sha256`

Every gate downstream of `MINTED` MUST verify that the artifact it is
about to accept was produced against the SAME YAML content as the
candidate's minted hash, using the SAME SHA-256 mechanism already used by
`scenarios.json` / `robustness_gate.py` — never a new hashing scheme. A
live, paper, or testnet `snapshot.json` MUST record
`strategy_yaml_sha256` for the exact YAML content loaded for that session;
it MUST NOT derive the value from a later filesystem read. A mismatch or
missing hash MUST refuse the artifact outright.
When a session is launched for a campaign candidate, that same snapshot
MUST also retain its `candidate_id` and strategy identity; a session without
this campaign provenance MAY be monitored but MUST NOT count as candidate
promotion evidence.
(Previously: content binding covered downstream analysis artifacts but did
not require a session snapshot to retain the exact executed YAML hash.)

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

#### Scenario: Session snapshot stamps the executed YAML hash

- GIVEN a live, paper, or testnet session starts with a resolved YAML
- WHEN its `snapshot.json` is written
- THEN `strategy_yaml_sha256` equals the SHA-256 of those exact loaded bytes
- AND a later edit of the YAML file does not alter the recorded value

#### Scenario: Candidate session retains its complete provenance tuple

- GIVEN a paper or testnet session launched for a minted candidate
- WHEN its `snapshot.json` is written
- THEN it records that candidate ID, strategy identity, and YAML SHA-256
- AND the absence of any value makes the session ineligible for promotion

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

**Compatibility note (Phase 7, judgment day round 1 de fix -- Finding D):**
Phase 7's re-derivation contract for `sensitivity` (see `reporting.py::
_recompute_verdict`) requires `details["criteria"]["dsr"]` and treats any
non-`"DIAGNOSTIC"` status on `bootstrap_pnl_ci_low`/`mc_p_value`/`pbo` as
corrupted evidence. This is a SHAPE CHANGE from the pre-Phase-7 four-criteria
scheme (where those three keys carried their own PASS/FAIL statuses, not
`"DIAGNOSTIC"`). The campaign persistence tables (`campaign_gate_results`
and the rest of the schema in `store.py::ensure_schema`) were introduced
entirely within this same change (`campaign-governance-layer`), which has
never shipped to production and has no persisted `rtbflow.db`/campaign
database anywhere carrying a `sensitivity` row of either shape (verified:
no `*.db` file in this repository contains a `campaign_gate_results` table
at all). No pre-Phase-7 persisted `sensitivity` row can therefore exist —
this is a compatibility break with NO possible affected data, not a defect,
and it is stated here rather than assumed.

### Requirement: Candidate-Scoped Session Evidence For `PAPER_PASSED` And
  `TESTNET_PASSED`

`PAPER_PASSED` MUST consume the existing structural paper/replay parity
evidence and bind its replay artifact plus paper `snapshot.json` to the
same `candidate_id`, strategy identity, and minted YAML SHA-256.
`TESTNET_PASSED` MUST consume real, completed testnet-session evidence
whose provenance preserves those same three values end-to-end. Every
counted testnet session MUST identify TESTNET, be non-dry-run, and show
actual session execution evidence; a dry-run, paper, mainnet, incomplete,
malformed, stale, or mismatched session MUST NOT count. The gate MUST pass
only when the candidate's matching, recency-qualified sessions meet the
configured minimum; missing or unverifiable evidence is `INCONCLUSIVE`.

Repository-level CI/smoke results and `mainnet_evidence.json`'s aggregate
MUST NOT serve as candidate evidence: neither contains the required
candidate/YAML binding. A genuine, matching failing candidate record MAY
produce `FAIL`; absent or insufficient proof MUST NOT reject the candidate.
(Previously: `TESTNET_PASSED` conservatively mirrored the mainnet-arming
aggregate and left the per-candidate contract unresolved.)

#### Scenario: Matching real testnet sessions pass for one candidate

- GIVEN the configured minimum of recent completed non-dry-run TESTNET sessions
- AND each preserves the candidate ID, strategy identity, and minted YAML hash
- WHEN that candidate's `TESTNET_PASSED` gate evaluates the evidence
- THEN it returns `PASS` and persists only those matching session references

#### Scenario: Dry-run or different-candidate evidence cannot count

- GIVEN otherwise well-formed sessions that are dry-run or have another candidate ID
- WHEN the candidate's `TESTNET_PASSED` gate evaluates them
- THEN they do not count and the result is `INCONCLUSIVE` if proof is insufficient

#### Scenario: Repository smoke does not promote a candidate

- GIVEN a passing repository-level testnet smoke/CI result but no bound real session evidence
- WHEN `TESTNET_PASSED` is evaluated
- THEN it returns `INCONCLUSIVE`, never `PASS` or `FAIL` from that CI result

### Requirement: Approved Candidate Traceability Is Continuous

For a candidate advancing beyond `MINTED`, the persisted evidence chain
MUST make the tuple `(candidate_id, strategy identity, strategy_yaml_sha256)`
traceable from minted YAML through Replay, Paper, Testnet, and the
`APPROVED_FOR_REAL` decision. Each stage MUST preserve the tuple or refuse
the evidence; an `APPROVED_FOR_REAL` decision MUST reference the matching
prior gate evidence and MUST NOT arm mainnet or submit an order.

#### Scenario: A complete approval chain is auditable

- GIVEN a candidate reaches `APPROVED_FOR_REAL`
- WHEN its persisted gate evidence is inspected in lifecycle order
- THEN Replay, Paper, and Testnet records share its candidate, strategy, and YAML hash
- AND the approval references that matching chain without enabling mainnet

#### Scenario: Broken provenance blocks approval

- GIVEN a Paper or Testnet record whose candidate, strategy, or YAML hash differs
- WHEN the next gate or approval aggregate evaluates the chain
- THEN it refuses that record and cannot advance the candidate
