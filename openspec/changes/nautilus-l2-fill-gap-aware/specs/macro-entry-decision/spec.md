# Macro Entry Decision Specification

## Purpose

Typed, auditable macro-context entry gating shared by strategy planning and runtime evaluation.

## Requirements

### Requirement: Typed Macro Entry Decision

Every evaluation MUST carry `MacroEntryDecision`: `ENFORCED_ALLOWED`, `ENFORCED_BLOCKED`, or `BYPASSED`. `EvaluationResult` and `Signal` MUST carry it. `market_mode` MUST remain a string and be empty only for `BYPASSED`; `market_mode_allows` MUST be `bool|null`, and null only when macro context was not evaluated. Serialization MUST be deterministic.

#### Scenario: Enabled context is allowed or blocked
- GIVEN an enabled/default strategy and a valid, fresh, direction- and mode-allowed `ContextState`
- WHEN evaluation runs
- THEN it emits `ENFORCED_ALLOWED`, the context mode, and `market_mode_allows: true`.

#### Scenario: Context failure is fail-closed
- GIVEN an enabled strategy with missing, invalid, stale, direction-disallowed, or market-mode-disallowed context
- WHEN evaluation runs
- THEN it emits `ENFORCED_BLOCKED` with a deterministic reason and preserves existing HOLD behavior.

#### Scenario: Disabled strategy bypasses context
- GIVEN an admitted source-compatible L2 strategy with `macro_entry_gate_enabled: false`
- WHEN evaluation runs without a ContextState
- THEN it never dereferences or fabricates context, emits `BYPASSED`, empty `market_mode`, and null `market_mode_allows`, then evaluates every non-macro condition plus freshness, cooldown, risk, sizing, brackets, and execution gates.

### Requirement: Shared Authority and Propagation

The YAML authority MUST default to `true`; no CLI/API/UI control is added. `YAMLSignalStrategy` MUST refresh and pass context only for enabled strategies; mixed strategy sets MUST retain context producers. BYPASSED evaluation MUST NOT use cached-context fallback. The decision MUST propagate unchanged through pending native entries, native trades, compat `SimulatedTrade` partials and `to_dict`, live snapshots, and L2 audit records. Metrics MUST keep decision counts separate and MUST NOT create an empty regime bucket in `by_market_mode`.

#### Scenario: Mixed planning preserves producers
- GIVEN a batch containing enabled and explicitly disabled strategies
- WHEN actors are planned
- THEN context producers remain for enabled strategies and may be omitted only for disabled ones.

#### Scenario: Decision survives all artifacts
- GIVEN an evaluation that is allowed, blocked, or bypassed
- WHEN native, compat, live, L2, and metrics artifacts serialize
- THEN the same decision and fields are present deterministically, with bypassed entries excluded from regime buckets and counted separately.

### Requirement: Exit Independence and Compatibility

`exit_on_context_invalidation` MUST remain independent and MUST use the real live `ContextState` and open-position policy. Disabling macro entry gating MUST NOT weaken live/compat freshness, cooldown, risk, sizing, bracket, execution, or exit gates. Existing default and missing-authority behavior MUST remain unchanged.

#### Scenario: Exit policy remains active
- GIVEN a position with `exit_on_context_invalidation: true` and a real live context invalidation
- WHEN exit evaluation runs
- THEN the position exits according to existing policy regardless of the entry decision authority.

#### Scenario: Default and compatibility remain enforced
- GIVEN a missing authority or a compat/live strategy
- WHEN evaluation runs
- THEN the authority is enabled and existing context, freshness, and execution gates remain enforced.

#### Scenario: Bypass serialization is stable
- GIVEN repeated evaluation of the same disabled strategy and timestamp
- WHEN results are serialized
- THEN bytes are identical, `market_mode` is empty, `market_mode_allows` is null, and no fabricated regime bucket exists.
