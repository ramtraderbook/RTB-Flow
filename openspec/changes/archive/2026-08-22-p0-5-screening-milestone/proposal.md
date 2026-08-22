# Proposal: P0-5 Screening-Bounded Generator Milestone

## Intent

Deliver a restart-safe path from natural language to one durable `VALIDATED` candidate without crossing the MVP safety boundary. Existing primitives are not productively composed: normal callers omit `StrategyIntent`, screening rank is financially misleading, and fresh validation is UI-owned and ephemeral.

## Proposal question round

- **Who owns orchestration?** Assume the server is authoritative; clients submit and observe.
- **When does validation stop?** Assume the first durably `VALIDATED` candidate ends the run; exhausted shortlists end as `COMPLETED_NO_VALIDATED_CANDIDATE`.
- **What remains available?** Assume manual workflows remain separate; the coordinator never invokes or recommends Save, Campaign, Paper, Testnet, or Mainnet.
- **How is priority defined?** Assume only signal evidence, cleanliness, coverage, diversity, and stable identity participate; financial estimates never do.

## Scope

### In Scope
- Server-owned NL assembly and atomic persistence of request, authoritative `StrategyIntent`, YAML variants, evidence, shortlist, attempts, and terminal result.
- Structural/semantic validation followed by real Nautilus SCREENING and a durable deterministic shortlist using screening-safe evidence only.
- Sequential fresh native replay with exact YAML, window, economics, fee, slippage, execution mode, planner, and fidelity binding; append-only receipts derive candidate lifecycle.
- Explicit terminal guardrails preventing downstream product or execution transitions.

### Out of Scope
- Automatic or coupled Save/Campaign/Paper/Testnet/Mainnet flows.
- Financial ranking, portfolio allocation, live capital, or signal/fill changes.

## Capabilities

### New Capabilities
- `generator-screening-milestone`: Bounded lifecycle, shortlist, fresh validation receipts, candidate state, exhaustion, and downstream guardrail.

### Modified Capabilities
- `nautilus-generator-screening`: Replace financial FitnessEvaluator rank/filter authority with deterministic screening-safe eligibility and priority evidence.

## Approach

Add a persisted coordinator around the generator, semantic validator, Cribado worker, and canonical fresh verifier. Keep SCREENING evidence immutable; derive candidate state from exactly bound fresh receipts. Use stable tie-breakers and no wall-clock decision inputs.

## Affected Areas

| Area | Impact | Description |
|---|---|---|
| `backend/` (LEGACY) | Modified, necessary | Generator API, coordinator, storage, callers |
| `backend_nautilus/` (CANONICAL) | Modified | Screening evidence and fresh verification contract |
| `frontend/`, `scripts/` | Modified | Submit NL and observe authoritative lifecycle |

## Risks

| Risk | Likelihood | Mitigation |
|---|---|---|
| Mismatched validation inputs | High | Exact normalized binding and independent receipt verification |
| Non-deterministic shortlist | Medium | Persist inputs/order; stable identity tie-breakers; prohibit wall-clock and finance fields |
| Fixture-only confidence | Medium | Real cache/aggTrades vertical smoke; label injected provider seams |

## Rollback Plan

Disable the coordinator entrypoint, preserve append-only evidence, and restore manual Generator/Validate Fresh behavior; additive state remains readable.

## Dependencies

- Nautilus venv, explicit real cache/aggTrades root, semantic validator, and canonical fresh runner.

## Success Criteria

- [ ] A normal NL request reaches persisted intent, multiple valid YAMLs, SCREENING, deterministic shortlist, and first durable `VALIDATED` candidate or exhaustion.
- [ ] Tests prove restart safety, exact binding, financial-field exclusion, deterministic ordering, and zero downstream calls.
- [ ] Real-data smoke distinguishes productive evidence from seams and preserves canonical fidelity/parity without wall-clock leakage.
