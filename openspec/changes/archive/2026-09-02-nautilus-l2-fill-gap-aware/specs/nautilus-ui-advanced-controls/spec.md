# Delta for Nautilus UI Advanced Controls

## MODIFIED Requirements

### Requirement: RunBody Advanced Fields

RunBody SHALL default `execution_mode` to `nautilus_trade_fill`, `planner_mode` to `warn`, `max_ticks` to `None`, and `use_indicator_cache` to `false`. It SHALL retain those controls, SHALL NOT expose `allow_native_experimental`, and MUST accept an explicit read-only L2 manifest reference only for backtest requests; absent or implicit roots are invalid.
(Previously: compat was default and native modes depended on `allow_native_experimental`.)

#### Scenario: Omitted execution mode
- GIVEN a run request omits advanced fields
- WHEN validated
- THEN trade-fill, planner warn, no max-ticks, and cache false are selected; removed opt-in fields cannot alter them.

#### Scenario: max_ticks remains explicit
- GIVEN max_ticks is omitted or set to a positive value
- WHEN the subprocess is built
- THEN its argument remains omitted or explicitly forwarded.

#### Scenario: L2 manifest is explicit
- GIVEN an L2 request has a manifest reference
- WHEN validated
- THEN only declared project-owned roots are eligible; no discovery/copy occurs.

### Requirement: Native Execution Gate

The API MUST allow `nautilus_l2_fill` only for explicit backtest scope with a valid manifest. Compat remains valid without any native opt-in. It MUST reject L2 for live/paper/testnet/cache/WFO/campaign/promotion and MUST NOT downgrade to another mode.
(Previously: every native mode required `allow_native_experimental` and L2 was rejected.)

#### Scenario: L2 backtest accepted
- GIVEN L2 and a valid manifest are submitted for backtest
- WHEN validation runs
- THEN the request is accepted as experimental.

#### Scenario: Disallowed scope rejected
- GIVEN L2 is requested outside backtest
- WHEN validation runs
- THEN HTTP 400 (or equivalent) explains the scope restriction.

### Requirement: Enum Validation

`execution_mode` MUST be one of the three supported values and `planner_mode` MUST remain `strict`, `warn`, or `compat`; invalid values remain HTTP 400. L2 scope and manifest validation SHALL happen before process launch.
(Previously: enum validation admitted a value that was unconditionally rejected later.)

#### Scenario: Invalid mode
- GIVEN an unknown execution mode
- WHEN validated
- THEN the request is rejected.

#### Scenario: Invalid max_ticks
- GIVEN max_ticks is zero or negative
- WHEN validated
- THEN the request is rejected.

### Requirement: Experimental and Warning Banners

A dedicated red warning MUST render for L2 results stating backtest-only, EXPERIMENTAL, conservative modeling, and no promotion. Trade-fill's obsolete global experimental banner remains absent; actor-plan warnings remain visible.
(Previously: every non-compat mode used one parity warning.)

#### Scenario: L2 banner
- GIVEN an L2 result
- WHEN results render
- THEN the dedicated scope and no-promotion warning is visible.

#### Scenario: Actor warning remains
- GIVEN an actor-plan warning in any result
- WHEN results render
- THEN the warning text remains visible.
