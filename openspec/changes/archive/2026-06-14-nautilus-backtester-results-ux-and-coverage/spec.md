# Spec: Nautilus Backtester Results UX & Test Coverage

## Purpose

Extend NautilusPanel.jsx with a per-trade inspection table, client-side export, and
per-exit-reason / per-market-mode breakdown tables. Separately, establish Vitest
test coverage for all 6 Nautilus frontend components.

No execution or fidelity paths are changed. The optional `avg_pnl` addition to
`metrics.by_market_mode` in `metrics.py` is purely additive.

---

## Domain: nautilus-results-ux

### Requirement: Per-Trade Table (C1)

The results view MUST render an interactive trades table when `result.trades` is
present, reusing `TradesDetailTable.jsx` without modification.

Columns (in order): direction, entry_time, exit_time, entry_price, exit_price, size,
exit_reason, pnl_net, pnl_pct, duration, max_adverse_excursion,
max_favorable_excursion, convergence_score, market_mode.

Numeric values MUST use European (es-AR) format via the existing `formatNumber.js`.

#### Scenario: Backtest completes with N trades

- GIVEN a backtest run returns `result.trades` with N > 0 entries
- WHEN the results section renders
- THEN a trades table displays all N rows with all required columns present
- AND numeric cells are formatted with European separators (e.g. `1.234,56`)

#### Scenario: Backtest returns 0 trades

- GIVEN `result.trades` is an empty array or absent
- WHEN the results section renders
- THEN an empty-state message is shown and no error is thrown

---

### Requirement: Client-Side Export (C2)

The panel MUST provide two export buttons that operate entirely in the browser
(no backend call).

#### Scenario: CSV Trades export

- GIVEN `result.trades` contains at least 1 row
- WHEN the user clicks "CSV Trades"
- THEN a `.csv` file downloads with a header row matching the column list and one
  data row per trade

#### Scenario: JSON Metrics export

- GIVEN `result.metrics` is present
- WHEN the user clicks "JSON Metrics"
- THEN a `.json` file downloads containing the full metrics object

#### Scenario: Export with 0 trades

- GIVEN `result.trades` is empty
- WHEN the user clicks "CSV Trades"
- THEN a `.csv` file downloads containing only the header row (no crash)

---

### Requirement: Advanced Breakdowns (C3)

The panel SHOULD render collapsible breakdown sections when the corresponding
metrics sub-objects exist, and MUST hide a section when its data is absent or empty.

#### Scenario: By-exit-reason table present

- GIVEN `result.metrics.by_exit_reason` is a non-empty object
- WHEN the results section renders
- THEN a "BY EXIT REASON" table shows columns: reason, count, win_rate, total_pnl, avg_pnl

#### Scenario: By-market-mode table present

- GIVEN `result.metrics.by_market_mode` is a non-empty object
- WHEN the results section renders
- THEN a "BY MARKET MODE" table shows columns: mode, trades, win_rate, total_pnl
- AND if `avg_pnl` is present per entry it MUST also be shown; if absent the column is omitted

#### Scenario: Breakdown absent

- GIVEN `result.metrics.by_exit_reason` is absent or empty
- WHEN the results section renders
- THEN the "BY EXIT REASON" section is not rendered and no error is thrown
- AND the same rule applies independently to `by_market_mode`

---

## Domain: nautilus-component-tests (B)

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

- Dark-theme color tokens: gain `#22c55e`, loss `#ef4444`, neutral `#f59e0b`.
- No changes to backtest execution, indicator pipeline, or fidelity paths.
- `metrics.py` change (add `avg_pnl` to `by_market_mode`) is optional and additive only.
- No pagination, no backend export endpoint, no NautilusPanel full rewrite.
