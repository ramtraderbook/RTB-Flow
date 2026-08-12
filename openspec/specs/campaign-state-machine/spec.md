# Campaign State Machine Specification

## Purpose

The candidate-strategy lifecycle (`IDEA` through `APPROVED_FOR_REAL` or
`CANDIDATE_REJECTED`) is governed by ONE frozen state table that is the sole
source of truth for which transitions may ever occur. This is a NEW
capability (`backend_nautilus/campaign/`) — full spec, no prior behavior to
modify. It defines the shared, ordered, fail-closed guard chain, the
compare-and-swap (CAS) write contract, the append-only audit log, and the
determinism constraint (no clock, no random source) that every other
campaign capability (`campaign-gate-writeonce`, `campaign-oos-onelook`,
`campaign-gate-contract`, `strategy-authoring-frontend`) depends on.

Reconciled against `design.md` (obs #3725, D-2/D-3): the guard order and
error taxonomy below are the design's, adopted verbatim as the testable
contract. This capability remains authoritative on the OBSERVABLE
behavior each guard enforces and the scenarios that pin it; the design is
authoritative on how that behavior is implemented (the fused
`apply_gate_result`/`mint()` entrypoints — see `campaign-gate-writeonce`).

## Requirements

### Requirement: Frozen State Table Is The Sole Source Of Truth

The system MUST define exactly 18 states: the 17-state chain `IDEA ->
GENERATED -> STATIC_VALIDATED -> SMOKE_PASSED -> SEMANTIC_VERIFIED -> MINTED
-> CRIBADO_PASSED -> REPLAY_PASSED -> WFO_PASSED -> SENSITIVITY_PASSED ->
SCENARIOS_PASSED -> LATENCY_PASSED -> OOS_PASSED -> APPROVED_FOR_PAPER ->
PAPER_PASSED -> TESTNET_PASSED -> APPROVED_FOR_REAL`, plus the single
absorbing state `CANDIDATE_REJECTED`. The table MUST encode exactly two
edge families and no others: (a) the 16 linear chain edges listed above,
and (b) one edge from EVERY non-terminal state (all 16 states other than
the terminal `APPROVED_FOR_REAL`) to `CANDIDATE_REJECTED` — 32 edges total.
Neither terminal state (`APPROVED_FOR_REAL`, `CANDIDATE_REJECTED`) MAY be
the source of ANY edge — the table simply contains no such edges, which is
also how a from-terminal attempt is refused (see the Ordered Guards
requirement, G3). No code path outside this table MAY decide whether a
transition is legal; every entrypoint (`transition()`, `apply_gate_result()`,
`mint()`) MUST consult the same table object.

#### Scenario: Full state set matches the frozen 18

- GIVEN the campaign state machine module is imported
- WHEN its state enum/set is enumerated
- THEN it contains exactly the 17 chain states plus `CANDIDATE_REJECTED`,
  no more and no fewer, in the order declared above

#### Scenario: Table is the only transition authority

- GIVEN a caller proposes a transition not present in the frozen table
  (e.g. `IDEA -> MINTED`, skipping every intermediate gate)
- WHEN it is evaluated by any entrypoint
- THEN it is refused with `IllegalTransition` regardless of any other
  guard's outcome

### Requirement: Ordered Fail-Closed Guards Shared By Every Entrypoint

Every entrypoint that can mutate a candidate's state (`transition()`,
`apply_gate_result()`, `mint()`) MUST evaluate the following guards in
this fixed order and MUST stop at the first failing guard, raising the
paired error, before evaluating any later guard or performing any write:

1. **G1 — Campaign exists**: the `campaign_id` in the request MUST refer
   to a persisted campaign row. Missing ⇒ `CampaignNotFound`.
2. **G2 — Candidate exists and belongs to the campaign**: the
   `candidate_id` MUST exist AND its persisted `campaign_id` MUST equal
   the request's `campaign_id`. Missing or belonging to a different
   campaign ⇒ `CandidateNotFound` (this is also how a cross-campaign
   ownership mismatch is caught — never treated as a stale-write, always
   as "no such candidate under this campaign").
3. **G3 — Legal edge**: `(from_state, to_state)` MUST be a declared edge
   in the frozen table (a chain edge, or the universal non-terminal ->
   `CANDIDATE_REJECTED` edge). Because neither terminal state sources any
   edge, an attempt whose persisted current state is terminal fails HERE,
   not via a separate terminal-state guard. Missing edge ⇒
   `IllegalTransition`.
4. **G4 — Ownership**: for the generic `transition()` entrypoint,
   `to_state` MUST be one of the two targets that entrypoint is scoped to
   (`GENERATED`, `CANDIDATE_REJECTED`) — see `campaign-gate-writeonce` for
   the full ownership map of the other 15 states. Any other target ⇒
   `GateOwnershipError`, unconditionally, regardless of whether the
   caller's CAS snapshot is fresh or the target's own preconditions would
   otherwise be satisfied. `apply_gate_result()` and `mint()` do not
   accept a caller-supplied `to_state` at all (their target is derived
   internally), so this guard is specific to the generic path.
5. **G5 — Target-specific preconditions**: entrypoint- and target-specific
   checks beyond graph legality — e.g. `mint()` requires
   `owner_approval_ts_ms` to be present (`OwnerApprovalMissing` if not);
   the OOS gate requires the campaign's one-look budget to be unconsumed
   (`OosAlreadySpentError` if not — see `campaign-oos-onelook`). These are
   subclasses of `PreconditionFailed`.
6. **G6 — Compare-and-swap match**: the caller-supplied expected snapshot
   (current `state` + `candidate_id` + `campaign_id`) MUST equal the row's
   on-disk values at the SAME instant as the write (atomic UPDATE, not a
   read-then-write race window). Mismatch ⇒ `StaleStateError`, and the row
   MUST be left unmodified.

**Ordering rationale** (identity before legality, legality before
ownership, ownership before preconditions, CAS last): reasoning about an
edge over a row that may not exist is meaningless, so identity is checked
first; an illegal edge is illegal regardless of any "authorization" the
caller presents, so the ownership error must never mask an illegal-edge
error; refusing a generic call toward a gate-owned target must fail
IDENTICALLY whether or not that target's own preconditions happen to be
satisfied — otherwise a caller could probe internal state (e.g. "does this
candidate already have owner approval?") by observing which error comes
back; CAS is evaluated last because it is the only guard with a race
condition and must be atomic with the write itself.

#### Scenario: Unknown campaign wins over an unknown candidate

- GIVEN a `transition()` call whose `campaign_id` does not exist AND whose
  `candidate_id` also does not exist
- WHEN it is evaluated
- THEN `CampaignNotFound` is raised (G1 fires before G2 is ever reached)

#### Scenario: Cross-campaign candidate mismatch is `CandidateNotFound`,
  never a stale-write

- GIVEN a caller's request names `campaign_id=A` for a `candidate_id` that
  is actually persisted under `campaign_id=B`
- WHEN it is evaluated
- THEN `CandidateNotFound` is raised — never `StaleStateError` — because
  identity (G2) is checked before the CAS guard (G6) is ever reached

#### Scenario: Illegal edge wins over gate ownership

- GIVEN a `transition()` call targeting a state that is both NOT a valid
  table edge from the current state AND gate-owned
- WHEN it is evaluated
- THEN `IllegalTransition` is raised (G3 fires before G4)

#### Scenario: Gate-owned target refuses the generic entrypoint even when
  its own preconditions and CAS snapshot are otherwise satisfiable

- GIVEN a `transition()` call to `WFO_PASSED` with a valid table edge, a
  CAS snapshot that matches the on-disk row exactly, and (hypothetically)
  every precondition that state would require if reached correctly
- WHEN it is evaluated via the generic `transition()` entrypoint rather
  than `apply_gate_result()`
- THEN `GateOwnershipError` is raised (G4) and no write occurs — the
  caller learns nothing about whether the target's preconditions would
  have passed

#### Scenario: A target precondition failure wins over a stale snapshot

- GIVEN a `mint()` call whose CAS snapshot is stale AND whose candidate
  has no recorded `owner_approval_ts_ms`
- WHEN it is evaluated
- THEN `OwnerApprovalMissing` (G5) is raised, not `StaleStateError` — the
  precondition guard runs before CAS

#### Scenario: Stale CAS snapshot is the last guard to fire

- GIVEN a call that passes G1 through G5 (known identities, valid edge,
  correct entrypoint for the target, satisfied preconditions) but whose
  CAS snapshot no longer matches the on-disk row (a concurrent writer won)
- WHEN it is evaluated
- THEN `StaleStateError` is raised and the on-disk row is unchanged

### Requirement: Compare-And-Swap Write Is Atomic With The Update

The write MUST be conditioned on the on-disk row's `(state, campaign_id)`
matching the caller's snapshot at the SAME instant as the write — an
atomic conditional UPDATE, not a separate read followed by a separate
write. A row that does not match (because a concurrent writer already
advanced it, or because the caller's snapshot was simply wrong) MUST
leave the on-disk row completely unmodified.

#### Scenario: Two concurrent writers, one wins

- GIVEN two callers both hold a snapshot of the same candidate at state
  `SCENARIOS_PASSED`, and both attempt to advance it to `LATENCY_PASSED`
  via the sanctioned entrypoint concurrently
- WHEN both writes are attempted
- THEN exactly one succeeds and the other raises `StaleStateError` without
  having mutated the row

### Requirement: `transition_log` Write Is Atomic With The State Update

Every successful transition, from ANY entrypoint, MUST append exactly one
row to the append-only `campaign_transitions` log in the SAME transaction
as the state-column update (and, for `apply_gate_result()`, in the SAME
transaction as the gate-evidence insert — see `campaign-gate-writeonce`).
If the transaction is interrupted (crash, exception, connection loss)
after the state update but before the log append, or vice versa, the
transaction MUST roll back entirely — the persisted state and the
persisted log MUST never disagree about the candidate's last successful
transition.

#### Scenario: Interrupted write leaves neither state nor log changed

- GIVEN a transaction that updates the candidate's state column and then
  fails before committing the paired `campaign_transitions` insert
- WHEN the transaction is inspected after the failure
- THEN the candidate's state column reads its PRE-transition value and no
  new `campaign_transitions` row exists for that attempt

#### Scenario: Successful transition always has a matching log row

- GIVEN any successful state-mutating call from any entrypoint
- WHEN the candidate's current state is read immediately afterward
- THEN a `campaign_transitions` row exists whose `to_state` equals that
  current state, committed in the same transaction as the update

### Requirement: Every Non-Terminal State Can Reach `CANDIDATE_REJECTED`

The frozen table MUST include the universal rejection edge from every one
of the 16 non-terminal states (including `IDEA` itself) to
`CANDIDATE_REJECTED`. A candidate MAY be rejected at any point in its
lifecycle, not only at gate failure. This edge is reachable through TWO
distinct entrypoints without contradiction: the generic `transition()`
path (an owner-initiated manual rejection, no gate evidence required) and
`apply_gate_result()` (a gate's `FAIL` verdict, which persists its
evidence and the rejection in the same transaction — see
`campaign-gate-writeonce`).

#### Scenario: Rejection reachable from the very first state

- GIVEN a candidate at `IDEA`
- WHEN the owner rejects it via the generic entrypoint with a reason
- THEN the transition to `CANDIDATE_REJECTED` succeeds and is logged

#### Scenario: Rejection reachable from a late-stage state via a gate FAIL

- GIVEN a candidate at `TESTNET_PASSED` whose next gate returns `FAIL`
- WHEN `apply_gate_result()` processes that verdict
- THEN the transition to `CANDIDATE_REJECTED` succeeds, logged together
  with the gate's evidence in the same transaction

### Requirement: Both Terminal States Have An Empty Outbound Set

Neither `APPROVED_FOR_REAL` nor `CANDIDATE_REJECTED` MAY appear as the
`from_state` (source) of any edge in the frozen table. Any attempted
transition whose persisted current state is one of these two MUST be
refused by guard G3 (`IllegalTransition` — there is no edge to find, not
a dedicated terminal-state error class) before ownership or CAS is ever
evaluated.

#### Scenario: No outbound edge exists from `APPROVED_FOR_REAL`

- GIVEN the frozen table
- WHEN edges with `from_state == APPROVED_FOR_REAL` are enumerated
- THEN the result set is empty

#### Scenario: No outbound edge exists from `CANDIDATE_REJECTED`

- GIVEN the frozen table
- WHEN edges with `from_state == CANDIDATE_REJECTED` are enumerated
- THEN the result set is empty

#### Scenario: Transition attempt from a terminal state is refused as an
  illegal edge

- GIVEN a candidate already at `CANDIDATE_REJECTED`
- WHEN any state-mutating call is attempted with that candidate's snapshot
- THEN `IllegalTransition` is raised (G3) regardless of the requested
  target — no gate ownership or CAS guard is ever reached

### Requirement: No Clock, No Random Source Inside The Module

The campaign state machine module MUST NOT read a wall clock (`time.time`,
`datetime.now`, `time.monotonic`) or any random/PRNG source
(`random`, `numpy.random`, `uuid4` for anything semantically load-bearing)
for any decision or persisted value. Every timestamp that reaches storage
MUST be the caller-supplied `ts_ms`, which is a required, non-defaulted
parameter of EVERY state-mutating entrypoint (`transition()`,
`apply_gate_result()`, `mint()`) — never derived inside the module, and
never silently defaulted when omitted (an omitted required parameter is a
construction-time error, not a domain guard the module raises). This is
strictly more conservative than the `_now_ms()` sim-time/wall-clock
pattern documented in CLAUDE.md § Fidelity, since the module reads no
clock in either mode.

#### Scenario: Module performs no time or randomness imports for
  decisions

- GIVEN the campaign state machine module's source
- WHEN it is scanned for `time`, `datetime`, `random`, or `numpy.random`
  usage outside of type hints/docstrings
- THEN no such usage exists in any code path that influences a guard
  decision or a persisted value

#### Scenario: Omitting the timestamp is a construction-time error, not a
  clock fallback

- GIVEN a call to any of `transition()`, `apply_gate_result()`, `mint()`
  without an explicit `ts_ms` argument
- WHEN the call is attempted
- THEN it fails to construct the call at all (missing required argument)
  — the module never substitutes a clock read for the missing value

#### Scenario: Identical inputs produce identical persisted timestamps

- GIVEN two state-mutating calls with byte-identical arguments including
  the same `ts_ms`, issued at different wall-clock instants
- WHEN both are replayed against equivalent starting snapshots
- THEN both persist the identical `ts_ms` value — no ambient clock reading
  leaks into the stored row
