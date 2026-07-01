# OrderFlow Indicator Contracts Specification

## Purpose

Define the public contract for indicator key names, value types, and enum values consumed by YAML strategies. Standardize indicator interfaces to prevent silent contract breaks and ensure backward-compatible evolution.

## Requirements

### Requirement: Public Indicator Contract Registry

The system SHALL maintain a formal registry of public indicator contracts specifying: key name (string), value type (float, int, str, bool, None), enum values (if applicable), and deprecation status. YAML strategies consume indicators exclusively through this contract. Any contract change MUST be backward-compatible or follow a deprecation cycle.

#### Scenario: Contract registry documents all orderflow keys

- GIVEN the completed indicator contract registry
- WHEN queried for orderflow indicator contracts
- THEN every `liq_*`, `funding_*`, `net_*`, `sweep_*`, `trapped_*`, `absorption_*`, and `imbalance_*` key has a documented contract with name, type, and enum values (if any)

#### Scenario: YAML resolution validates against contract

- GIVEN a YAML strategy referencing indicator keys
- WHEN the YAML resolver processes the strategy
- THEN every referenced key is validated against the contract registry; unknown keys produce a WARNING with the key name; known deprecated keys produce a deprecation notice

### Requirement: sweep_direction Normalization

The `sweep_direction` indicator SHALL publish normalized values `"UP"` and `"DOWN"` as canonical. Legacy values `"BUY"` and `"SELL"` SHALL be retained as deprecated aliases that resolve to `"UP"` and `"DOWN"` respectively. A one-time deprecation warning SHALL be emitted when a YAML strategy consumes the legacy values. The normalization occurs at publish time — internal calculation MAY use either representation.

#### Scenario: New YAML uses canonical values

- GIVEN a YAML strategy with condition `sweep_direction == "UP"`
- WHEN the condition is evaluated during backtest
- THEN the condition matches when the sweep direction is upward; no deprecation warning is emitted

#### Scenario: Legacy YAML uses deprecated values

- GIVEN a YAML strategy with condition `sweep_direction == "BUY"`
- WHEN the condition is evaluated
- THEN the condition resolves `"BUY"` to `"UP"` and matches correctly; a one-time deprecation warning is emitted: "sweep_direction: 'BUY' is deprecated, use 'UP'"

#### Scenario: sweep_direction absent data

- GIVEN a backtest period with no sweep events detected
- WHEN sweep_direction is queried
- THEN the value is `None` (not "UP", "DOWN", or any default); YAML conditions evaluate as non-triggering

### Requirement: Coverage and Semantics Matrix

The system SHALL include `docs/ORDERFLOW_COVERAGE_MATRIX.md` documenting every Módulo 3.0 and 3.1 indicator with: key name, module, actor (Nautilus port status), value type, semantic definition, canonical status, and known limitations. This matrix is the single source of truth for indicator coverage.

#### Scenario: Matrix covers all 3.0/3.1 indicators

- GIVEN the completed coverage matrix
- WHEN inspected for any Módulo 3.0 or 3.1 indicator
- THEN the matrix contains an entry with key name, module (3.0/3.1), Nautilus actor status (ported/not-ported/N-A), value type, semantic summary, and canonical status

#### Scenario: Matrix documents absent-data behavior

- GIVEN an indicator whose data source may be unavailable in backtest
- WHEN the matrix entry is inspected
- THEN the entry documents the absent-data behavior (None vs zero vs N/A) and the conditions under which data is unavailable

#### Scenario: Matrix documents deferred redesign indicators

- GIVEN sweep, trapped, absorption, and imbalance indicators
- WHEN their matrix entries are inspected
- THEN each entry marks current definition as CANONICAL and includes a "Future redesign" reference to `canonical-orderflow-semantics-redesign`

### Requirement: Contract Backward Compatibility

Any change to an existing indicator's public contract (key rename, type change, enum value removal) SHALL follow a deprecation cycle: (1) add new contract alongside old, (2) emit deprecation warning on old usage, (3) remove old contract in a future major change. Silent contract breaks are prohibited.

#### Scenario: Key rename follows deprecation cycle

- GIVEN an indicator key `old_key` being renamed to `new_key`
- WHEN the rename is implemented
- THEN both `old_key` and `new_key` publish identical values; `old_key` usage emits a deprecation warning; removal of `old_key` is deferred to a documented future change

#### Scenario: Enum value addition is non-breaking

- GIVEN an indicator with enum values `["A", "B"]` adding value `"C"`
- WHEN the new value is published
- THEN existing YAMLs checking `== "A"` or `== "B"` are unaffected; no warning is emitted; YAMLs MAY optionally consume `"C"`
