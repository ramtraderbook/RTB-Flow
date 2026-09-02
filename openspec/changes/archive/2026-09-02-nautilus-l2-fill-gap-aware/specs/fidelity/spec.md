# Delta for Fidelity

## MODIFIED Requirements

### Requirement: result_class Classification Based on All Four Gates

`nautilus_trade_fill` MUST be `VALIDATED` iff all four gates pass, `EXPERIMENTAL` for warning/skipped/absent/unreadable evidence, and hard-exit or `BLOCKED` for explicit failure. Missing `fidelity_gates_summary.json` defaults `EXPERIMENTAL`. Compat remains `COMPAT` (`RESULT_COMPAT`); cache remains `SCREENING`. L2 is always `EXPERIMENTAL`, never promotion evidence, and explicit failures still block.
(Previously: L2 was unsupported; existing trade-fill/compat/cache rules remain unchanged.)

#### Scenario: All four gates passed
- GIVEN trade-fill and all four gates passed
- WHEN classification runs
- THEN result class is `VALIDATED`.

#### Scenario: Trade parity warning
- GIVEN trade parity warns while other gates pass
- WHEN trade-fill classification runs
- THEN result class is `EXPERIMENTAL`.

#### Scenario: Any gate failed
- GIVEN any trade-fill gate explicitly fails
- WHEN initialization/classification runs
- THEN it hard-exits before output or reports `BLOCKED`.

#### Scenario: Missing summary
- GIVEN the gate summary is absent or unreadable
- WHEN trade-fill classification runs
- THEN result class defaults to `EXPERIMENTAL`.

#### Scenario: Compat retains compatibility classification
- GIVEN compat with any gate state
- WHEN classification runs
- THEN result class is `COMPAT` (`RESULT_COMPAT`), never `VALIDATED`.

#### Scenario: L2 never validates
- GIVEN L2 with passing gates
- WHEN classification runs
- THEN it is `EXPERIMENTAL` and promotion is rejected.

#### Scenario: L2 failed gate is explicit
- GIVEN an L2 gate fails
- WHEN initialization runs
- THEN it blocks without fallback.

## ADDED Requirements

### Requirement: L2 Fidelity Proof Chain

L2 acceptance MUST link requirement, producer, immutable snapshot, ReplayBundle v3, canonical metrics, verifier, and observation. Captured input MUST descend from a pre-existing maintainer-approved recorder-root authority with exact root/project/kind/issuer/revision; producer tools MUST consume, never emit or self-approve, it. They MUST select closed recorder files, exclude the active writer/lock target, verify Parquet metadata/schema/time and overlapping acquired aggTrades, and emit a hash-bound receipt. Bundle class MUST derive from authority+receipt: captured roots yield `captured_market`, fixture roots yield fixture; caller text cannot select it. This is structural local-operator trust, not protection from a hostile filesystem administrator. One bounded eligible Aug-2026 interval suffices; 100-day continuity is not required.

#### Scenario: Real replay is attributable
- GIVEN closed raw-L2 and overlapping aggTrades are isolated without source mutation
- WHEN evidence is collected
- THEN authority/receipt, deterministic IDs, source/frozen hashes, bounds, gaps, YAML/execution, version, and audit hash are recorded.

#### Scenario: Missing overlap fails closed
- GIVEN raw-L2 and aggTrades lack the requested overlap
- WHEN preparation runs
- THEN no captured receipt/bundle is emitted and no substitute is discovered.

#### Scenario: Producer cannot self-approve
- GIVEN arbitrary raw paths or producer-created authority
- WHEN captured preparation starts
- THEN it rejects before copying and leaves recorder files unchanged.

#### Scenario: Exact audit is independently consumed
- GIVEN an authority-admitted replay completes
- WHEN CLI, API, and verifier consume it
- THEN CLI atomically persists canonical metrics, API consumes them, and verifier revalidates the chain/class.

#### Scenario: Windows atomic failure preserves prior result
- GIVEN a valid existing `metrics.json`
- WHEN temp flush/fsync, sharing-sensitive `os.replace`, or target readback fails
- THEN the run fails, preserves/restores the last good target, and cleans only owned same-directory temp/backup files.

#### Scenario: Fixture cannot certify
- GIVEN fixture authority/input
- WHEN fidelity is evaluated
- THEN captured verification refuses it and no promotion is possible.

### Requirement: Deterministic Streaming Fidelity

Replay MUST remain deterministic, same-timestamp ordered, bounded-memory, and read-only; gaps MUST clear state and suppress matching until reseed.

#### Scenario: Repeat and bound hold
- GIVEN identical bound input larger than memory
- WHEN replay runs twice
- THEN fills/audit match and memory stays bounded without source copying.
