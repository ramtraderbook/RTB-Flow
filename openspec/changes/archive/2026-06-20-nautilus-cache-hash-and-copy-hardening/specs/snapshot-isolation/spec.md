# Delta for Snapshot Isolation

## ADDED Requirements

### Requirement: snapshot_copy Nested-Mutation Isolation

Mutating a nested mutable value inside one snapshot returned by `snapshot_copy` MUST NOT affect
any other snapshot (earlier, later, or sibling strategy context in a batch). This isolation MUST
hold for the known nested key shape `bar_stats_*_history` (`list[dict]`). A CI test MUST encode
this as an executable invariant that fails the moment any code path introduces in-place nested
mutation.

#### Scenario: Mutating a nested history entry does not affect an earlier snapshot

- GIVEN two snapshots A and B returned by `snapshot_copy` for the same day (B captured later)
- WHEN a `dict` entry inside `B["bar_stats_4h_history"]` is mutated in place
- THEN `A["bar_stats_4h_history"]` is unaffected (no shared inner-dict reference)

#### Scenario: Mutating a nested history entry does not affect a sibling strategy's snapshot

- GIVEN two batch-strategy contexts that each received a copy of the same snapshot via
  `snapshot_copy`
- WHEN one context mutates a nested `bar_stats_*_history` entry in place
- THEN the other context's copy of that entry is unaffected

#### Scenario: Nested-mutation isolation test fails before hardening (red phase)

- GIVEN the pre-fix one-level copy behavior of `snapshot_copy`
- WHEN the isolation test performs a genuine in-place mutation of a nested dict entry
- THEN the test FAILS, confirming the trap is real and the test has diagnostic value

### Requirement: Copy Hardening Does Not Change Published Values

The hardening of `snapshot_copy` (whether via targeted nested copy, tripwire test, or both) MUST
NOT change any indicator value published in the snapshot stream. The happy-path output of the
cache evaluation pipeline MUST remain bit-exact before and after this change.

#### Scenario: Snapshot values are unchanged after hardening

- GIVEN a set of cached snapshots produced before this change
- WHEN the same cache is read after the hardening lands
- THEN every `(ts, vals, meta)` triple has identical `vals` contents — no indicator key added,
  removed, or mutated
- AND `code_hash` is NOT bumped by Finding B changes (no cache invalidation from this finding)

#### Scenario: Determinism is preserved end-to-end

- GIVEN the same input data, strategy config, and cache state
- WHEN the evaluator runs before and after the copy hardening
- THEN backtest metrics are bit-exact across both runs
