# Strategy Authoring Front-End Specification

## Purpose

The owner's normalized brief must become a validated, verified, and frozen
strategy YAML before any evaluation gate ever runs against it. This is a
NEW capability — full spec, no prior behavior to modify. It is
assistant-driven (Claude authors the strategy YAML directly from the brief
-- there is no intermediate `StrategyDesign` type anywhere in the codebase;
see the `GENERATED` requirement below), explicitly NOT Generator-driven (the
LLM Generator remains a
separate, unrelated tool). It governs the `StrategyBrief` input contract,
the `IDEA -> GENERATED -> STATIC_VALIDATED -> SMOKE_PASSED ->
SEMANTIC_VERIFIED -> MINTED` sub-chain, the owner's pre-mint parameter
checkpoint, and the immutability guarantee that everything downstream
binds to after minting.

## Requirements

### Requirement: `StrategyBrief` Eight-Section Input Contract

Campaign creation MUST accept a `StrategyBrief` with exactly these eight
sections: (1) market, (2) trade directions (long/short/both), (3)
reference capital, (4) sizing, (5) execution parameters, (6) in-sample and
out-of-sample backtest windows (OOS reserved — see `campaign-oos-onelook`),
(7) strategy parameters (optionally empty), (8) trading logic in natural
language. A brief missing any of the eight sections MUST be refused at
`IDEA` creation — no partial campaign is created.

#### Scenario: Complete brief creates a campaign at `IDEA`

- GIVEN a `StrategyBrief` with all eight sections populated (§7 may be an
  explicit empty value, which is valid)
- WHEN campaign creation is invoked
- THEN a campaign row is created at `IDEA` persisting the full brief

#### Scenario: Brief missing a required section is refused

- GIVEN a `StrategyBrief` missing section (5) execution parameters
- WHEN campaign creation is invoked
- THEN it is refused before any row is persisted, identifying the missing
  section

### Requirement: Section 4 (Sizing) Maps Onto The Existing Convergence
  Model; `fixed_cash_risk` Is Not Modeled

`StrategyBrief` §4 (sizing) MUST be persisted and MUST map onto the
EXISTING convergence-based percent-of-capital sizing model
(`position_size.base_pct` / `per_extra_optional` / `max_pct`). A brief
requesting a `fixed_cash_risk` mode (cash risk per trade sized from
stop-loss distance, with a "skip when unsatisfiable, no fallback to
minimum lot" rule) MUST be accepted as a persisted field but MUST NOT be
translated into any signal-engine behavior — that mode is explicitly not
modeled, and the signal engine is not modified by this capability. Any run
report that would otherwise show a count of skipped entries under that
rule MUST show `not_modeled`, never a fabricated `0`.

#### Scenario: `fixed_cash_risk` brief is persisted but not enacted

- GIVEN a `StrategyBrief` §4 requesting `fixed_cash_risk` sizing
- WHEN the campaign is created and later authored into a YAML
- THEN the brief's sizing request is persisted verbatim, but the
  generated YAML's `position_size` block uses the convergence-based
  percent-of-capital model, never a cash-risk field the signal engine
  does not support

#### Scenario: Cash-risk skip counter reports `not_modeled`

- GIVEN a candidate whose brief requested `fixed_cash_risk` sizing
- WHEN any run report is produced that would include a skipped-entries
  count for that rule
- THEN the field reads `not_modeled`, never `0`

### Requirement: Symbol Validates Fail-Closed Against The Supported Set

`StrategyBrief.symbol` MUST be validated against the set of currently
supported symbols (today: `BTCUSDT` only) at campaign creation. An
unsupported symbol (e.g. a legacy `EURUSD`/`H1`-style value inherited from
RTB-MT5 briefs) MUST be refused loudly — no campaign row is created, and
the refusal MUST NOT default to `BTCUSDT` or any other symbol silently.

#### Scenario: Supported symbol creates a campaign

- GIVEN a `StrategyBrief` with `symbol="BTCUSDT"`
- WHEN campaign creation is invoked
- THEN the campaign is created normally

#### Scenario: Unsupported symbol is refused, not silently substituted

- GIVEN a `StrategyBrief` with `symbol="EURUSD"`
- WHEN campaign creation is invoked
- THEN it is refused with an error identifying the unsupported symbol, and
  no campaign row (not even a rejected one) is created

### Requirement: `GENERATED` — YAML Authored From The Brief With
  Acceptance Examples

The `GENERATED` state MUST be backed by a YAML file authored by the
assistant from the brief's §8 natural-language logic and §7 parameters,
together with a set of acceptance examples (see `SEMANTIC_VERIFIED`
below), and its content-hash (sha256) computed at generation time. The
YAML file and its hash together are the evidence for this state.

#### Scenario: Generation produces a file and a hash together

- GIVEN a candidate at `IDEA` with a complete brief
- WHEN the generation step runs
- THEN a YAML file exists on disk, its sha256 is computed, and the
  candidate transitions to `GENERATED` with both recorded

### Requirement: `STATIC_VALIDATED` — Reuses The Existing R01-R08+RA01
  Validator

The `STATIC_VALIDATED` state MUST be backed by a passing run of the
EXISTING semantic validator (`backend/signals/semantic_validator.py`,
rules R01-R08 + RA01) against the generated YAML — this capability MUST
NOT re-implement or fork that validator. This occupies the brief's
"compilation" slot: RTB-Flow YAML strategies do not compile.

#### Scenario: Passing validator transitions the candidate

- GIVEN a `GENERATED` candidate whose YAML passes every R01-R08+RA01 rule
- WHEN the static-validation step runs
- THEN the candidate transitions to `STATIC_VALIDATED`, with the
  validator's own pass result as evidence

#### Scenario: Failing validator refuses the transition, not `MINTED`
  fallback

- GIVEN a `GENERATED` candidate whose YAML fails at least one rule
- WHEN the static-validation step runs
- THEN the candidate does NOT transition to `STATIC_VALIDATED` (it either
  stays at `GENERATED` for correction, or is routed to
  `CANDIDATE_REJECTED` by the owner) — it never silently proceeds

### Requirement: `SMOKE_PASSED` — Short Backtest Proves Loadability, Not
  Performance

The `SMOKE_PASSED` state MUST be backed by a short `run_backtest_nautilus.py`
run (minimal window) demonstrating: the strategy loads, every referenced
indicator key resolves, and at least one signal evaluation is emitted.
This gate MUST NOT read or report any PnL/WR figure as part of its
evidence — it is not a performance claim.

#### Scenario: Smoke run with a resolving strategy transitions the
  candidate

- GIVEN a `STATIC_VALIDATED` candidate whose YAML references only
  resolvable indicator keys
- WHEN the smoke check runs a minimal-window backtest
- THEN it observes at least one signal evaluation and the candidate
  transitions to `SMOKE_PASSED`

#### Scenario: Unresolvable indicator key blocks the transition

- GIVEN a `STATIC_VALIDATED` candidate whose YAML references an indicator
  key not present in the registry
- WHEN the smoke check runs
- THEN the transition to `SMOKE_PASSED` does not occur and the failure
  identifies the unresolved key

### Requirement: `SEMANTIC_VERIFIED` — New Acceptance-Example Contract

No prior artifact for "acceptance examples reproducing against the
engine" exists anywhere in RTB-Flow (exploration.md, confirmed). This
capability DEFINES the contract: each acceptance example generated
alongside the YAML at `GENERATED` MUST specify (a) a concrete historical
reference point (timestamp + market snapshot OR a synthetic
indicator-state fixture) and (b) the expected evaluation outcome (signal
direction, or explicit no-signal) that the brief's natural-language logic
implies at that point. `SEMANTIC_VERIFIED` requires running the strategy
through the SAME engine used by `SMOKE_PASSED` against every example and
comparing the actual emitted evaluation to the declared expectation.

#### Scenario: All examples reproduce — transition succeeds

- GIVEN a `SMOKE_PASSED` candidate with three acceptance examples, each
  declaring an expected signal outcome
- WHEN semantic verification runs the engine against all three
- THEN all three actual outcomes match their declared expectations and
  the candidate transitions to `SEMANTIC_VERIFIED`, with the per-example
  comparison recorded as evidence

#### Scenario: One mismatching example blocks the transition

- GIVEN the same three examples, where one's actual engine outcome
  contradicts its declared expectation
- WHEN semantic verification runs
- THEN the candidate does NOT transition to `SEMANTIC_VERIFIED`, and the
  evidence records exactly which example(s) mismatched and how

#### Scenario: An example with no declared expectation is invalid

- GIVEN an acceptance example missing its expected-outcome field
- WHEN semantic verification is attempted
- THEN it refuses to run rather than treating the missing field as
  "no signal expected"

### Requirement: Owner Checkpoint On The Inferred Parameter Space Before
  `MINTED`

If `StrategyBrief` §7 (parameters) was submitted empty, the assistant MUST
infer a parameter space (each parameter's range and step) from the §8
natural-language logic and present it for approval BEFORE `MINTED` can be
reached. This approval MUST be recorded as its own artifact — with the
caller-supplied timestamp required by `campaign-state-machine` — and MUST
be bound to the specific parameter-space proposal it approves (a later,
silently-changed proposal does not inherit an earlier approval). `MINTED`
is NOT automatic: the minting function MUST refuse to run without a
matching approval record when §7 was originally empty.

#### Scenario: Empty §7 requires approval before minting

- GIVEN a `SEMANTIC_VERIFIED` candidate whose brief §7 was submitted empty
  and whose inferred parameter space has not yet been approved
- WHEN the minting step is attempted
- THEN it refuses with `OwnerApprovalMissing` and the candidate stays at
  `SEMANTIC_VERIFIED`

#### Scenario: Approval matching the current proposal unblocks minting

- GIVEN the same candidate, now with an owner approval record whose
  approved parameter-space content matches the currently-proposed one
  exactly
- WHEN the minting step is attempted
- THEN it proceeds and the candidate transitions to `MINTED`

#### Scenario: Approval bound to a stale proposal does not unblock a
  changed one

- GIVEN an owner approval recorded against parameter-space proposal V1,
  and the assistant has since revised the inferred space to V2
- WHEN the minting step is attempted
- THEN it refuses — the V1 approval does not satisfy V2's checkpoint
  requirement

#### Scenario: Non-empty §7 skips the inference checkpoint

- GIVEN a candidate whose brief §7 was submitted with explicit parameter
  values (not empty)
- WHEN the minting step is attempted after `SEMANTIC_VERIFIED`
- THEN no parameter-inference approval is required (the owner already
  supplied the parameters directly in the brief)

### Requirement: `MINTED` Freezes The YAML By Content Hash

`MINTED` MUST compute (or reuse, if unchanged since `GENERATED`) the
YAML's sha256 and record it as the candidate's immutable
`strategy_yaml_sha256`, reusing the EXISTING mechanism already present in
`scenarios.json`'s `meta.strategy_yaml_sha256` / `robustness_gate.py` —
not a new hashing scheme. From this point on, the YAML file content bound
to that hash MUST NOT change; every downstream gate content-binds against
this exact hash (`campaign-gate-contract`).

#### Scenario: Post-mint edit is detected, not silently accepted

- GIVEN a `MINTED` candidate and its YAML file is subsequently edited on
  disk (by any means)
- WHEN any downstream gate reads that YAML's current sha256 and compares
  it to the candidate's minted hash
- THEN the mismatch is detected and the artifact is refused
  (`ContentMismatchError`, per `campaign-gate-contract`) — the edit is
  never silently accepted as the same candidate

#### Scenario: Minted hash is reused verbatim downstream

- GIVEN a `MINTED` candidate with a recorded `strategy_yaml_sha256`
- WHEN any downstream gate's artifact envelope is inspected
- THEN its `meta.strategy_yaml_sha256` (or equivalent embedded hash) is
  compared against the SAME value recorded at `MINTED`, not a
  re-derivation using a different algorithm or scope
