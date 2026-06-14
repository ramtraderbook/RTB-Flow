# Exploration: nautilus-backtester-results-ux-and-coverage

## Current State

**NautilusPanel.jsx** (`frontend/src/components/nautilus/NautilusPanel.jsx`, 1066 lines)
- Monolithic component; all styles inline via a single `S` object at the top.
- Polls `GET /api/nautilus/backtest/runs/{id}/status` every 2s, then on `status === 'done'` fetches `GET /api/nautilus/backtest/runs/{id}/result` and stores the full payload in local `result` state (line 418).
- **`result.trades` IS in the response but is never rendered** — the component uses only `result.metrics`, `result.equity_curve`, and `result.report_text`.
- Metrics grid (lines 1023–1035) shows 12 fields in a 2-column layout: PnL Net, PnL %, Win Rate, Profit Factor, Total Trades, Max Drawdown, Sharpe, Expectancy, Avg Win, Avg Loss, SQN, Calmar.
- `report_text` is shown as a scrollable monospace log box (max-height 200px).
- No per-trade table, no export buttons, no `by_exit_reason`/`by_market_mode` breakdowns.

**`/api/nautilus/backtest/runs/{run_id}/result` payload** (`backend_nautilus/api/backtest_routes.py`, lines 760–809):
```
{
  run_id, strategy, date_from, date_to, execution_mode,
  validation_status, result_class, gate_status, gate_metadata,
  cache_source, cache_mode, cache_dir, actor_plan, cache_stats,
  trades: [...],       // from results/nautilus_{run_id}_{strat}/trades.json
  metrics: {...},      // from metrics.json
  equity_curve: [...], // from equity.json
  report_text: ""      // from report.txt
}
```

**trades.json schema** (docs/NAUTILUS_BACKTESTER_USAGE.md, lines 89–111):
Fields: `id`, `strategy_name`, `direction`, `entry_time` (ms), `entry_price`, `exit_time` (ms), `exit_price`, `exit_reason`, `pnl_gross`, `pnl_net`, `pnl_pct`, `duration_seconds`, `max_favorable`, `max_adverse`, `convergence_score`, `market_mode`, `position_size_usdt`, `leverage`, `is_partial`.

**metrics.json available breakdowns** (`backend_nautilus/backtest/metrics.py`, lines 163–238):
- `by_exit_reason`: keyed by reason string → `{count, win_rate, total_pnl, avg_pnl, avg_duration_seconds}`
- `by_market_mode`: keyed by mode string → `{trades, win_rate, total_pnl}` (no avg_pnl or avg_duration)
- `by_convergence_score`: keyed by score 1–5 → `{trades, win_rate, avg_pnl, total_pnl}`
- Plus scalar fields: `sortino_ratio`, `avg_rr`, `max_consecutive_wins/losses`, `avg_duration_seconds`, `avg_winner/loser_duration_seconds`, `total_fees`, `max_stagnation_days`, `gross_profit`, `gross_loss`, `final_capital`, `initial_capital`

**TradesDetailTable.jsx** (`frontend/src/components/nautilus/TradesDetailTable.jsx`, 346 lines)
- Built for the live panel (`snapshot.trade_history`), but column definitions are a PERFECT field-name match for backtest trades.json schema:
  `id`, `direction`, `entry_time`, `exit_time`, `entry_price`, `exit_price`, `position_size_usdt`, `exit_reason`, `pnl_net`, `pnl_pct`, `duration_seconds`, `max_adverse`, `max_favorable`, `convergence_score`, `market_mode` — all present in backtest trades.json.
- Uses `@tanstack/react-virtual` (ROW_H=34, OVERSCAN=12) for DOM-efficient rendering of large lists.
- Built-in exit_reason multi-select filter and sortable columns.
- Already uses `formatTimestamp`, `formatDuration`, `formatPnl`, `formatPct` from `../../utils/formatNumber` — European locale (es-AR).
- Prop signature: `trades = []` — single array prop.
- **Conclusion: FULLY REUSABLE as-is for backtest trades. Zero code changes needed in the component itself.**

**Formatter utilities** (`frontend/src/utils/format.js`, `frontend/src/utils/formatNumber.js`):
- `format.js`: `formatNumber` uses `es-ES` locale. `formatUSD`, `formatPercent2`, `formatSigned` available.
- `formatNumber.js`: `formatNumber` uses `es-AR` locale. Both produce European format (punto miles, coma decimal).
- TradesDetailTable imports from `../../utils/formatNumber` (es-AR). NautilusPanel uses its own inline `numVal.toFixed(decimals)` — does NOT use European format. This is a pre-existing gap (out of scope for this change but worth noting).

**Established test patterns** (`frontend/src/components/nautilus/ControlBar.test.jsx`, `frontend/src/components/generator/CachePanel.test.jsx`, `frontend/src/test/setup.js`):
- Vitest + @testing-library/react + @testing-library/user-event
- `global.fetch = vi.fn(async (url, init) => {...})` with a URL-pattern dispatcher helper
- `beforeEach` sets mock, `afterEach` calls `vi.restoreAllMocks()`
- `cleanup()` runs globally in setup.js after each test
- `screen.findByText(...)` for async (after fetch), `screen.getByText(...)` for sync
- `userEvent.setup()` + `await user.click(...)` for interactions
- No WS mocking pattern exists yet (NautilusLivePanel is untested)

**Vitest config** (`frontend/vite.config.js`):
- `environment: 'jsdom'`, `globals: true`, `setupFiles: ['./src/test/setup.js']`, `css: false`
- Includes all `src/**/*.{test,spec}.{js,jsx,ts,tsx}`

**Components in scope for Workstream B** (all in `frontend/src/components/nautilus/`):

| Component | External deps | Testing complexity |
|---|---|---|
| `RollingMetricsBar.jsx` | `formatNumber` only | Low — pure presentational |
| `SignalLog.jsx` | `formatNumber` only | Low — pure presentational, local state for expand |
| `TradesDetailTable.jsx` | `@tanstack/react-virtual`, `formatTimestamp`/`formatPnl`/etc. | Medium — virtualizer needs scroll-element workaround |
| `NautilusPanel.jsx` | fetch only (no WS) | Medium-High — 1066-line monolith, complex state machine |
| `OHLCChart.jsx` | recharts `ResponsiveContainer` + `LineChart` | Medium — recharts jsdom width=0 workaround |
| `NautilusLivePanel.jsx` | `useNautilusLive` (WebSocket hook) + all above sub-components | High — WS hook must be vi.mock'd |

## Affected Areas

- `frontend/src/components/nautilus/NautilusPanel.jsx` — add trades section + breakdowns + export buttons
- `frontend/src/components/nautilus/TradesDetailTable.jsx` — reuse as-is (no changes)
- `frontend/src/utils/formatNumber.js` — already has all helpers needed for export/breakdowns
- `frontend/src/utils/format.js` — used by NautilusPanel MetricItem internally
- `backend_nautilus/backtest/metrics.py` — read-only; exposes by_exit_reason and by_market_mode
- `backend_nautilus/api/backtest_routes.py` — read-only; already returns full trades array in result payload
- Test files to create: `NautilusPanel.test.jsx`, `NautilusLivePanel.test.jsx`, `OHLCChart.test.jsx`, `TradesDetailTable.test.jsx`, `RollingMetricsBar.test.jsx`, `SignalLog.test.jsx`

## Approaches

### C1 — Per-trade table
- **Option A (recommended): Reuse TradesDetailTable as-is** — zero new component code; virtualization + filter + sort already built; field names match exactly. Cons: 440px fixed height may feel cramped. Effort: Low.
- **Option B: Build lightweight inline table** — full layout control but duplicates logic. Effort: High.

### C2 — Export
- **Option A (recommended): 100% client-side Blob download** — `result.trades`/`result.metrics` already in browser; `URL.createObjectURL(new Blob([...]))` + `a.click()`. No backend changes. Effort: Low.
- **Option B: Backend endpoint** — unnecessary since data is already client-side. Effort: Medium.

### C3 — Advanced metric breakdowns
- **Option A (recommended): Inline collapsible tables in NautilusPanel** — `<details>/<summary>` matching ADVANCED section (line 834); BY EXIT REASON + BY MARKET MODE (+ optional convergence). Note: `by_market_mode` lacks avg_pnl → either additive metrics.py change or drop column. Effort: Low-Medium.
- **Option B: Dedicated BreakdownPanel sub-component** — testable in isolation; adds a file. Effort: Medium.

### B — Component tests (effort order)
1. `RollingMetricsBar.test.jsx` — props render + formatting.
2. `SignalLog.test.jsx` — signals array, colors, expand.
3. `TradesDetailTable.test.jsx` — mock `useVirtualizer`, test filter/sort.
4. `NautilusPanel.test.jsx` — mock fetch routes, drive idle → running → done.
5. `OHLCChart.test.jsx` — `vi.mock('recharts', ...)` stubs.
6. `NautilusLivePanel.test.jsx` — `vi.mock('../../hooks/useNautilusLive')` synthetic state.

Mock stubs:
- `vi.mock('@tanstack/react-virtual', () => ({ useVirtualizer: () => ({ getTotalSize: () => 0, getVirtualItems: () => [], measureElement: () => {} }) }))`
- `vi.mock('recharts', () => ({ ResponsiveContainer: ({children}) => children, LineChart: ({children}) => <div>{children}</div>, ... }))`
- `vi.mock('../../hooks/useNautilusLive', () => ({ default: () => ({state: mockState, isConnected: true}) }))`

## Risks

1. **NautilusPanel monolith (1066 lines)** — additions push toward ~1250 lines; full-component testing needs a 5-step async mock. Mitigation: extract `ResultsSection.jsx` and test in isolation if needed.
2. **useVirtualizer in jsdom** — needs real scroll container; scrollHeight=0. Mitigation: `vi.mock` at module level; test logic not virtual rendering.
3. **Recharts + jsdom** — ResponsiveContainer measures via ResizeObserver → 0. Mitigation: `vi.mock('recharts')` with stubs (width=-1 warning is known-harmless).
4. **by_market_mode missing avg_pnl** — metrics.py returns `{trades, win_rate, total_pnl}`. Mitigation: one-line additive metrics.py change or drop column.
5. **Large trade payloads** — `/result` returns all trades unpaginated. Acceptable for local tool; virtualization handles rendering.
6. **NautilusLivePanel test isolation** — renders all 4 sub-components. Mitigation: mock `useNautilusLive`, render children, assert structure/data flow.

## Ready for Proposal
Yes — scope well-defined, all data shapes confirmed, TradesDetailTable reuse clear, no new backend endpoints needed (except optional avg_pnl addition to metrics.py), test patterns established.
