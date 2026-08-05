# Campaign Gate Write-Once Specification

## Purpose

Every state in the campaign lifecycle other than `IDEA` and `GENERATED`
MUST be unreachable except through an entrypoint that persists its
justifying evidence in the SAME transaction as the state write. This is a
NEW capability — full spec, no prior behavior to modify. It closes the
hole that would otherwise let a bug, a test, or a future caller write a
gate-owned state (e.g. `WFO_PASSED`) without the corresponding artifact
ever having been verified.

Reconciled against `design.md` (obs #3725, D-3): the design considered and
REJECTED two conventional mechanisms — (a) a refusal-list inside the
generic `transition()` paired with a private writer function each gate
imports, and (b) a capability-token class constructible only by the gate
and checked by `transition()` — because both are Python-forgeable (any
caller can import the "private" function, or construct an equivalent
token object; there is no language-level access control being relied on).
The design instead FUSES persistence of evidence and persistence of the
state transition into ONE function, ONE transaction, so there is no
public call signature that can reach a gate-owned state without its
evidence existing. This capability's requirements below are stated
BEHAVIORALLY so they hold under that fused-entrypoint mechanism (and would
hold under any other mechanism that satisfies the same observable
guarantee): a gate-owned state cannot be reached without its
corresponding persisted evidence, written in the same transaction.

## Requirements

### Requirement: Exhaustive And Non-Overlapping State Ownership Map

The system MUST define a total mapping from every one of the 17 non-`IDEA`
states to exactly one reachability path:

| State | Reachable via | Evidence persisted in the same transaction |
|---|---|---|
| `GENERATED` | the generic entrypoint (authoring's YAML-generation step) | none required — this is the one non-`IDEA` state NOT gate-owned |
| `STATIC_VALIDATED` | the evidence-fused gate entrypoint, static-validation gate | validator result (R01-R08+RA01 outcome) |
| `SMOKE_PASSED` | the evidence-fused gate entrypoint, smoke gate | smoke-run artifact reference |
| `SEMANTIC_VERIFIED` | the evidence-fused gate entrypoint, semantic-verification gate | per-example comparison result |
| `MINTED` | its own dedicated entrypoint (precondition-fused: owner-approval checkpoint + YAML content hash freeze — no `GateResult`, since minting is not an evaluation) | the owner-approval record + the frozen `yaml_sha256` |
| `CRIBADO_PASSED` | the evidence-fused gate entrypoint, Cribado gate | `metrics.json` reference + `result_class` |
| `REPLAY_PASSED` | the evidence-fused gate entrypoint, Replay gate | `metrics.json` reference + `result_class` |
| `WFO_PASSED` | the evidence-fused gate entrypoint, WFO gate | `wfo.json` reference + `verdict` |
| `SENSITIVITY_PASSED` | the evidence-fused gate entrypoint, robustness gate | `robustness.json` reference + threshold evaluation |
| `SCENARIOS_PASSED` | the evidence-fused gate entrypoint, scenarios gate | `scenarios.json` reference + `promotion_gate` |
| `LATENCY_PASSED` | the evidence-fused gate entrypoint, latency gate | latency receipt reference |
| `OOS_PASSED` | the evidence-fused gate entrypoint, OOS gate (governed jointly with `campaign-oos-onelook`) | `metrics.json` reference over the frozen OOS window |
| `APPROVED_FOR_PAPER` | the evidence-fused gate entrypoint, paper-approval aggregate gate | the invoked latency/robustness receipt checks' own results |
| `PAPER_PASSED` | the evidence-fused gate entrypoint, paper-parity gate | paper-parity evidence reference |
| `TESTNET_PASSED` | the evidence-fused gate entrypoint, testnet-evidence gate | `mainnet_evidence.json` session reference |
| `APPROVED_FOR_REAL` | the evidence-fused gate entrypoint, real-approval gate | the aggregate of prior gate evidence this gate certifies |
| `CANDIDATE_REJECTED` | EITHER the generic entrypoint (manual owner rejection, no evidence required) OR the evidence-fused gate entrypoint (any gate's `FAIL` verdict, evidence attached) | none for the manual path; the failing gate's evidence for the gate-driven path |

`IDEA` is outside this map entirely: it is written exactly once by
campaign creation (the genesis operation), which has no `from_state` and
therefore never passes through any state-mutating entrypoint at all.

#### Scenario: Ownership map covers all 17 non-`IDEA` states

- GIVEN the ownership map
- WHEN every state in the frozen 18-state set except `IDEA` is looked up
- THEN each resolves to exactly one reachability path, with no state
  unmapped and no state reachable via more than one CONTRADICTORY path
  (the two legitimate paths into `CANDIDATE_REJECTED` are not
  contradictory — see below)

#### Scenario: `IDEA` has no gate owner

- GIVEN the ownership map
- WHEN `IDEA` is looked up
- THEN it is absent from the map (campaign creation is outside the
  gate-ownership system entirely)

### Requirement: A Gate-Owned State Is Never Reached Without Its
  Persisted Evidence, In The Same Transaction

For every state in the ownership map marked "evidence-fused gate
entrypoint," reaching that state MUST, within the same atomic transaction,
also have persisted the evidence row (gate id, verdict, artifact
reference and content hash, and the structured details the verdict was
derived from) that justifies it. There MUST be no way to observe a
candidate at such a state without also being able to find the evidence
row that unlocked it — the evidence and the transition are written
together or not at all.

#### Scenario: Every candidate at a gate-owned state has matching evidence

- GIVEN any candidate currently persisted at `WFO_PASSED` (or any other
  gate-owned, non-`MINTED` state)
- WHEN the evidence table is queried for a row linked to that candidate's
  transition into that state
- THEN exactly one matching evidence row exists, referencing the same
  gate and the artifact that justified the verdict

#### Scenario: A failed evidence write leaves the state unmoved

- GIVEN a gate evaluation whose evidence insert would fail (e.g. a
  constraint violation, a connection loss) partway through the fused
  entrypoint's transaction
- WHEN the transaction is inspected afterward
- THEN neither the evidence row nor the state transition exists — the
  candidate remains at its prior state

#### Scenario: `MINTED` requires its own precondition evidence, not a
  `GateResult`

- GIVEN a candidate whose brief left §7 empty and whose inferred parameter
  space has not yet been approved
- WHEN the minting entrypoint is attempted
- THEN it refuses (precondition guard, see `campaign-state-machine` G5)
  and no `MINTED` transition occurs — minting is not reachable without
  its own required evidence (the approval record + the computed hash)
  even though it uses a different entrypoint shape than a `GateResult`

### Requirement: No Public Call Signature Can Reach A Gate-Owned State
  Without Evidence

The generic entrypoint MUST be structurally incapable of writing any
gate-owned target: it MUST NOT accept, directly or indirectly, a
caller-supplied `to_state` equal to any of the 15 evidence-fused states
(everything except `GENERATED` and `CANDIDATE_REJECTED`'s manual path). A
caller attempting to reach one of those states through the generic
entrypoint MUST be refused with `GateOwnershipError` (guard G4 of
`campaign-state-machine`) BEFORE any evidence or CAS check is evaluated —
the refusal does not depend on whether the caller happens to also supply
plausible-looking evidence inline; the generic entrypoint has no
parameter through which evidence could even be attached.

#### Scenario: Generic entrypoint has no evidence parameter to exploit

- GIVEN the generic entrypoint's full call signature
- WHEN it is inspected
- THEN it accepts no `verdict`, `artifact_path`, `artifact_sha256`, or
  `details` parameter of any kind — there is no way to pass evidence
  through it even if the ownership guard were somehow bypassed

#### Scenario: Direct call to a mid-chain gate-owned state is refused
  regardless of inline data

- GIVEN a valid table edge, a non-terminal source state, and a fresh CAS
  snapshot for a transition to `SCENARIOS_PASSED`
- WHEN the generic entrypoint is called (not the evidence-fused gate
  entrypoint) with any additional data the caller attempts to attach
- THEN `GateOwnershipError` is raised and no write occurs

#### Scenario: Direct call to `CANDIDATE_REJECTED` without evidence still
  succeeds via the manual path — but cannot impersonate a gate

- GIVEN a valid rejection edge from any non-terminal state and a fresh CAS
  snapshot
- WHEN the generic entrypoint is called with `to_state=CANDIDATE_REJECTED`
  and a plain reason string (the legitimate manual-rejection path)
- THEN the transition succeeds, logged with `actor="owner"` and no
  gate-evidence row — it is never recorded as though a gate produced the
  rejection

### Requirement: Table Edits Alone Cannot Newly Authorize Direct Writes

Because the evidence-fused entrypoint derives its target state from the
gate's own declared identity (a static gate-id-to-state mapping), not from
a caller-suppliable parameter, and because the generic entrypoint refuses
any target outside `{GENERATED, CANDIDATE_REJECTED}` unconditionally,
adding a new edge to the frozen table alone MUST NOT grant the generic
entrypoint the ability to write a gate-owned state.

#### Scenario: A hypothetical new table edge still requires the
  evidence-fused entrypoint

- GIVEN a frozen-table variant that adds a new edge into a gate-owned
  state from an additional source state
- WHEN the generic entrypoint attempts to use that new edge
- THEN `GateOwnershipError` is still raised — the new edge makes the
  transition graph-legal but confers no evidence-writing authority
