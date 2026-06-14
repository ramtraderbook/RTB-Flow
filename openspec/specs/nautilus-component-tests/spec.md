# Spec: Nautilus Component Tests

## Purpose

Establish Vitest test coverage for all 6 Nautilus frontend components. Each component
receives a co-located test file with baseline assertions and proper dependency mocking.

---

## Requirements

### Requirement: Vitest Baseline Coverage

Each of the 6 Nautilus frontend components MUST have a co-located Vitest test file
(`*.test.jsx`) that renders the component and asserts at least one core behavior.

Covered components: NautilusPanel, NautilusLivePanel, OHLCChart, TradesDetailTable,
RollingMetricsBar, SignalLog.

#### Scenario: Full test suite passes

- GIVEN all 6 test files are present
- WHEN `cd frontend && npm test` runs
- THEN all new tests pass and no previously passing tests regress

#### Scenario: External dependencies mocked

- GIVEN components import `recharts`, `@tanstack/react-virtual`, or `useNautilusLive`
- WHEN the test suite runs under jsdom
- THEN those modules are mocked so zero-width/zero-height rendering does not
  cause test failures

#### Scenario: TradesDetailTable renders trade rows

- GIVEN a `trades` prop containing 3 mock entries
- WHEN `TradesDetailTable` is rendered in a test
- THEN 3 data rows are present in the output

---

## Constraints

- All tests must run under Vitest with jsdom.
- Heavy external deps (recharts, @tanstack/react-virtual) MUST be mocked.
- No changes to component implementation (test-only additions).
- Tests co-locate with components to follow project convention.
