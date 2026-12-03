# Nautilus L2 Fill Replay Specification

## Purpose

Replay.

## Requirements

### Requirement: Producer-Native Replay Bundle

Bundles MUST bind ordered checkpoint/diff/aggTrade shards with approved-root path/hash/schema/source/bounds/segment. aggTrade MUST provide `timestamp`, `price`, `quantity`, `is_buyer_maker`. Converters MAY derive ticks/bars; discovery/copying/bucketed-depth are forbidden. Other sources MUST be typed.

#### Scenario: Aligned bundle proceeds
- GIVEN shard bounds/schema/hashes/coverage match
- WHEN validated
- THEN construction may proceed with persisted mapping.

#### Scenario: Invalid binding fails closed
- GIVEN binding is reduced/changed/unmapped/uncovered/overlapping/non-boolean
- WHEN validated
- THEN construction stops without fallback.

### Requirement: Executable Strategy and Execution Identity

Bundles MUST bind exact `load_loaded_strategy` YAML bytes/hash/identity and execution instrument (`BTCUSDT-PERP.BINANCE` or verified `make_instrument`)/latency/fees/sizing/brackets/warmup/margin. Reduced shapes are invalid. `macro_entry_gate_enabled` MUST be boolean/default-true, planner/`TriggerEvaluator`-bound, without CLI/API/UI control.

#### Scenario: Identity mismatch blocks construction
- GIVEN validated YAML/authority/identity/execution mutates
- WHEN replay starts
- THEN it fails before engine/actor construction.

#### Scenario: Operator input authority is exact and fail-closed
- GIVEN `emit` or bundle validation receives an operator-input authority
- WHEN its canonical bytes, immutable roots, root-relative strategy/execution paths, hashes, sizes, full execution identity/derivation, predecessor capture-authority hash, preparer, self-approval flag, or EXPERIMENTAL backtest-only non-promotable scope differs
- THEN it rejects before opening strategy or constructing an engine.

#### Scenario: Omitted macro gate preserves behavior
- GIVEN strategy omits gate
- WHEN planned
- THEN it is true, retains context actors, and preserves behavior.

#### Scenario: L2 strategy may disable macro entry gating
- GIVEN a source-compatible strategy sets the gate false
- WHEN macro context fails
- THEN only macro entry checks bypass; nonmacro, sizing, brackets, risk, execution, and independent exits remain enforced.

#### Scenario: Planner and runtime cannot drift
- GIVEN loaded authority is false
- WHEN planning/evaluation run
- THEN both use false; only then MAY context actors be omitted, and mismatch rejects.

### Requirement: Structural Typed Admission Integrity

Admission MUST provide structural in-process integrity. Only `bind_l2_composition` MAY issue it; no ordinary public/module alternate issuer/admit path exists. Before discovery it MUST revalidate exact config identity and complete bound snapshot. Copy/deepcopy/pickle/serialization/reuse/direct-construction and shallow/deep/reconstructed configs MUST reject. Retained config/actor/mapping/context/execution mutation MUST reject. Normal admissions MUST be isolated and weak-lifecycle safe.

#### Scenario: Ordinary forgery is rejected
- GIVEN admission is copied, serialized, reconstructed, reused, directly constructed, or retained state mutates
- WHEN discovery/construction occurs outside the binder
- THEN it rejects before discovery without alternate admission or fallback.

#### Scenario: Normal admissions remain isolated
- GIVEN multiple admissions and one expires or mutates
- WHEN another is checked
- THEN authority neither transfers nor leaks; the unaffected admission remains valid.

#### Scenario: Same-process hostile introspection is excluded
- GIVEN hostile Python already has unrestricted closure/frame/global/object/reflection/monkeypatch access
- WHEN it attacks admission internals
- THEN resistance is outside acceptance: this is not a security boundary; native/out-of-process authority is a separate change.

### Requirement: Existing Producer Composition

Replay MUST reuse DataLoader/catalog converters, `build_raw_actors_and_strategy`, preloaded seams, and bounded streaming; parallel pipelines are forbidden.

#### Scenario: Configured YAML drives native orders
- GIVEN valid bundle and loader-accepted YAML
- WHEN replay executes
- THEN `YAMLSignalStrategy` produces configured native orders/L2 fills.

### Requirement: Checkpointed Continuity and Ordering

Checkpoints MUST seed segments; UPDATE/DELETE MUST be deterministic. Gaps MUST CLEAR/suppress until reseed. Auxiliary/L2/strategy/order events MUST be deterministic without lookahead.

#### Scenario: Gap suppresses fills
- GIVEN same-time auxiliary/L2 events then a gap
- WHEN replay runs
- THEN ordering repeats, CLEAR occurs, and no fill precedes reseed.

### Requirement: Native Matching and Segment Isolation

Eligible segments MUST use NautilusTrader 1.231.0 `L2_MBP`/`OrderBookDelta(s)`, consumption, conservative queueing, and fresh orders/brackets/latency/positions/fees/ledger. Boundaries MUST censor without synthetic closes; only contained trades affect PnL.

#### Scenario: Partial fill and boundary censorship
- GIVEN consumption and boundary-crossing exposure
- WHEN matching/finalization runs
- THEN partial fills are deterministic, exposure is censored, and next segment starts flat.

### Requirement: Eligibility, Audit, Compatibility, and Scope

Eligibility MUST use bound warmup+margin, never wall clock. Reports MUST include sources/hashes/durations/gaps/reseeds/exclusions/reasons/fills/censorship and fixture-vs-real evidence. Replay remains backtest-only `EXPERIMENTAL`, never promotion/paper/testnet/live; existing modes remain unchanged.

#### Scenario: Short segment is excluded honestly
- GIVEN duration is below bound warmup plus margin
- WHEN eligibility runs
- THEN exclusion reports duration/reason.

#### Scenario: Replay is deterministic
- GIVEN identical bundle/configuration
- WHEN replay runs twice
- THEN fills, segments, and audit bytes match.
