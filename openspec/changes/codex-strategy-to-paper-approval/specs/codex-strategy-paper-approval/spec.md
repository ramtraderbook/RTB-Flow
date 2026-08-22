# Codex Strategy Paper Approval Specification

## Purpose

Define Codex TUI profiles ending at `APPROVED_FOR_PAPER` without downstream launch.

## Requirements

### Requirement: Codex Preserves P0-5 And Campaign Authority

The repository skill MUST author a complete request, brief, controls, acceptance examples, and at least two distinct YAML candidates. It MUST persist `StrategyIntent` before semantic evaluation, then drive cached SCREENING, non-financial ranking, shortlist, Fresh, `VALIDATED`, and Campaign. Brief sections, IS/OOS, and inferred parameters MUST remain content-bound owner checkpoints before minting; no prevalidated candidate or external model provider MAY bypass this flow.

#### Scenario: Natural language enters the real flow
- GIVEN a complete owner-confirmed Codex bundle
- WHEN the bounded operation starts
- THEN one durable lineage advances through the existing authorities in order

### Requirement: SCREENING Ledger And Fresh Window Are Exact

Full-IS cached SCREENING MUST persist each accepted signal's timestamp and price with candidate, YAML, window, and ledger hashes; cached PnL/WR MUST NOT become evidence. `bounded_demo` MUST use `screening-signal-trailing-7d/v1`: anchor on the latest accepted signal; end at the earlier of exclusive IS end and the next UTC-day boundary; start exactly seven days earlier. The half-open interval MUST contain the anchor, stay inside IS, have complete authoritative raw coverage, and remain sealed; otherwise it MUST fail closed. `full_is` MUST retain its window.

#### Scenario: Seven-day selection succeeds
- GIVEN an eligible anchor and seven completely covered IS days
- WHEN bounded Fresh is selected
- THEN one immutable seven-day interval is persisted

#### Scenario: Real overlap is absent
- GIVEN the anchor or a required day lacks authoritative raw coverage
- WHEN selection is attempted
- THEN Fresh is not launched

### Requirement: Fresh Is The Typed Replay Witness

Bounded Fresh MUST disable cache reuse, run canonical Nautilus over the sealed interval, and require a `nautilus_trade_fill`. Its complete exact-binding receipt MUST satisfy Campaign REPLAY with `evidence_scope="bounded_executability_fidelity"` and `full_is_performance_claim=false`; Campaign MUST NOT launch another IS replay.

#### Scenario: Campaign consumes Fresh once
- GIVEN an accepted bounded Fresh receipt
- WHEN Campaign advances from CRIBADO
- THEN it verifies that receipt and spawns no full-IS replay

### Requirement: Later Bounded Stages Are Deterministic And Real

`bounded_demo` WFO MUST use sealed Fresh dates, cache-free native execution, and `k=2,is_days=3,oos_days=1,purge_days=1,embargo_days=1,optimize=false`. Sensitivity MUST use only the Fresh native ledger with seed `42` and `1000` trials. Scenarios and latency MUST use the sealed dates and cache-free native producers. Market replays MUST use authoritative raw data. Missing coverage, trades, artifacts, or metrics MUST fail closed; fixtures, mocks, cached PnL, dry runs, or invented metrics MUST NOT advance state.

#### Scenario: Bounded IS stages are sealed
- GIVEN bounded REPLAY passed
- WHEN WFO, sensitivity, scenarios, and latency run
- THEN their real inputs, configurations, hashes, and scopes match this plan

### Requirement: Bounded OOS Is Deterministic And One-Look

`approved-oos-leading-7d/v1` MUST seal the first seven days of the approved OOS before reading outcomes. It MUST stay inside OOS, require complete raw coverage, run cache-free canonical Nautilus, and consume the campaign one-look exactly once. Shorter OOS MUST fail closed.

#### Scenario: OOS cannot be cherry-picked
- GIVEN an unspent approved OOS of at least seven days
- WHEN the bounded look is revealed
- THEN its leading seven-day interval is immutable

### Requirement: Demo Evidence Cannot Masquerade As Edge

Bounded artifacts MUST persist these scopes and `full_is_performance_claim=false`:

| Stage | `evidence_scope` |
|---|---|
| REPLAY | `bounded_executability_fidelity` |
| WFO | `bounded_stability_smoke` |
| sensitivity | `bounded_trade_robustness` |
| scenarios | `bounded_execution_stress` |
| latency | `bounded_latency_stress` |
| OOS | `bounded_one_look_demo` |
| approval | `bounded_demo_readiness` |

Bounded evidence MAY reach `APPROVED_FOR_PAPER` but MUST NOT be relabeled, displayed, exported, or consumed as full-IS edge/performance. `full_is` behavior and gates MUST remain unchanged.

#### Scenario: Profile mismatch fails closed
- GIVEN bounded evidence in a full-IS slot
- WHEN a gate consumes it
- THEN advancement is refused without reinterpretation

### Requirement: Resume Is Idempotent And Approval Is A Hard Stop

Resume MUST follow durable evidence without duplicating Campaign, gates, or OOS consumption. At `APPROVED_FOR_PAPER` it MUST return the receipt with zero Paper, Testnet, Mainnet, or real-capital calls.

#### Scenario: Approved resume launches nothing
- GIVEN durable `APPROVED_FOR_PAPER`
- WHEN the operation resumes
- THEN it returns the same receipt and launches nothing
