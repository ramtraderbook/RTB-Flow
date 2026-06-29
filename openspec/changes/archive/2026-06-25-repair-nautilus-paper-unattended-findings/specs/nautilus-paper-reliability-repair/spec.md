# Nautilus Paper Reliability Repair — Delta Spec

> Change: repair-nautilus-paper-unattended-findings
>
> Source: `openspec/changes/repair-nautilus-paper-unattended-findings/specs/nautilus-paper-reliability-repair/spec.md`
>
> Delta type: ADDED (new capability) — targeted reliability repairs on the existing paper runtime.
> Modified capabilities from `openspec/specs/paper-session-control/spec.md` are documented per-requirement below.

## ADDED Requirements

### Requirement: Resume preserves open-position management state
The system MUST preserve open-position management state across restart for unattended paper sessions, including direction, entry, SL/TP, partial/trailing state, and remaining percentage. It MUST NOT invent a pending exchange order from pre-restart state when the paper execution venue does not persist that order.

#### Scenario: Restart with open position
- GIVEN a paper session has an open position with SL/TP/partial management state
- WHEN the runtime restarts
- THEN the session MUST resume with equivalent management state
- AND the resumed position MUST remain eligible for normal exit processing

#### Scenario: Restart without open position
- GIVEN a paper session has no open position
- WHEN the runtime restarts
- THEN no open-position management state MUST be restored

### Requirement: Halted sessions remain visible without snapshot
The system MUST discover HALTED sessions from `gaveup.json` even if `snapshot.json` is missing.

#### Scenario: gaveup exists, snapshot missing
- GIVEN a session directory contains `gaveup.json`
- AND `snapshot.json` is absent
- WHEN halted sessions are enumerated
- THEN the session MUST be reported as HALTED

#### Scenario: neither file exists
- GIVEN a session directory contains neither file
- WHEN halted sessions are enumerated
- THEN the session MUST NOT be reported as HALTED

### Requirement: Partial-exit rejection retries the same intent
The system MUST retry a rejected partial exit as a bounded reduce-only intent before escalating.

#### Scenario: First reject
- GIVEN a partial exit request is rejected or denied
- WHEN retry policy is evaluated
- THEN the system MUST retry the same reduce-only partial intent within a bounded limit
- AND the system MUST NOT silently flatten the full position

#### Scenario: Retry budget exhausted
- GIVEN bounded retries for the partial exit are exhausted
- WHEN the final retry fails
- THEN the system MUST raise CRITICAL status
- AND the system MUST require manual intervention while preserving the gate

### Requirement: State writes are atomic
The system MUST write paper runtime state atomically.

#### Scenario: Normal state write
- GIVEN runtime state is ready to persist
- WHEN the state is saved
- THEN readers MUST observe either the previous complete state or the new complete state
- AND partial writes MUST NOT be observable

#### Scenario: Write interruption
- GIVEN a write is interrupted
- WHEN the state file is later read
- THEN the file MUST remain valid or revert to the prior valid state

### Requirement: Session ID is contained before write use
The system MUST validate and contain `session_id` before any write path uses it.

#### Scenario: Valid session ID
- GIVEN a valid session_id within the allowed session root
- WHEN a write path is resolved
- THEN the path MUST be accepted for use

#### Scenario: Invalid session ID
- GIVEN a session_id that escapes the allowed session root or is malformed
- WHEN a write path is resolved
- THEN the system MUST reject the write target

### Requirement: Supervisor stop is graceful before kill fallback
The system MUST prefer a per-session stop request before any kill fallback during shutdown.

#### Scenario: Stop request succeeds
- GIVEN a running supervised paper session
- WHEN shutdown begins
- THEN the system MUST send a stop request first
- AND MUST NOT use kill fallback

#### Scenario: Stop request times out
- GIVEN the stop request does not complete within the bounded wait
- WHEN shutdown continues
- THEN the system MAY use kill fallback
- AND the timeout MUST be bounded

### Requirement: Failed entry does not create false open position state
The system MUST not record a position as open when native entry submission fails.

#### Scenario: Entry submission fails
- GIVEN a strategy submits an entry
- AND native submission fails before acceptance
- WHEN strategy state is updated
- THEN the position MUST remain closed in strategy state

#### Scenario: Entry submission accepted
- GIVEN a strategy submits an entry
- AND native submission is accepted
- WHEN strategy state is updated
- THEN the position MAY be marked open

### Requirement: Open state rollback matches submit outcome
The system MUST keep entry open-state ownership aligned with accepted or submitted order state.

#### Scenario: Submit rejected
- GIVEN entry state was tentatively prepared
- WHEN submit is rejected
- THEN the tentative open-state MUST be rolled back

#### Scenario: Submit accepted
- GIVEN entry submit is accepted
- WHEN order state is persisted
- THEN the open-state MUST remain consistent with the accepted order state

### Requirement: JSON payloads MUST NOT contain non-finite values

All JSON state, snapshot, trade/history, indicator, equity, and persisted-capital payloads written by the paper runtime MUST NOT contain `NaN`, `Infinity`, or `-Infinity` values. Every `json.dumps` call that writes to disk or publishes a WS snapshot SHALL use `allow_nan=False` after sanitization has removed or replaced non-finite values.

Non-finite values MAY be replaced with JSON `null` or a string sentinel `"NON_FINITE"`. The sanitization step MUST log at WARNING level when a non-finite value is encountered, including the key path.

#### Scenario: Snapshot field contains NaN

- GIVEN a computed indicator value (e.g., `unrealized_pnl` or a rolling metric) evaluates to `float('nan')`
- WHEN `_build_snapshot()` serializes the snapshot to JSON
- THEN `json.dumps` with `allow_nan=False` does NOT raise `ValueError`
- AND the NaN value is replaced with `null` in the serialized output
- AND a WARNING log entry records the key path that contained the non-finite value

#### Scenario: Trade log field contains Infinity

- GIVEN a trade record contains `realized_pnl` = `float('inf')` due to a computation edge case
- WHEN the trade record is serialized to JSON for the live trade recorder
- THEN `json.dumps` with `allow_nan=False` does NOT raise `ValueError`
- AND the Infinity value is replaced with `null` in the serialized output

#### Scenario: Indicator rolling metric produces NaN

- GIVEN a rolling standard deviation or percentile computes `NaN` (e.g., from division by zero or a single-sample window)
- WHEN the indicator value is serialized as part of a snapshot or indicator payload
- THEN the NaN value is sanitized to `null` before serialization
- AND the snapshot write succeeds without `ValueError`

#### Scenario: Equity history contains Infinity

- GIVEN an equity tracking computation produces `float('inf')` (e.g., from a division-by-zero drawdown calculation)
- WHEN the equity history is serialized to JSON
- THEN the Infinity value is sanitized to `null` before serialization

#### Scenario: Persisted capital fallback contains NaN

- GIVEN `_save_state` or `_read_crash_recovery_state` computes a `capital` value of `float('nan')`
- WHEN the state is serialized to JSON
- THEN the NaN value is sanitized to `null` or a safe default (e.g., `0.0`) before serialization
- AND the write succeeds without `ValueError`

#### Scenario: All values are finite

- GIVEN all computed fields in a payload are finite numbers, strings, bools, or nested containers thereof
- WHEN the payload is sanitized and serialized
- THEN the sanitizer is a no-op (no changes to any value)
- AND the output is bit-identical to what `json.dumps` would produce without sanitization (modulo `allow_nan` behavior)
