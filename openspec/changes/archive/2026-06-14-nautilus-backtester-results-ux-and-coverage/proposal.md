# Proposal: Nautilus Backtester Results UX & Test Coverage

## Intent

The Nautilus backtest already returns `trades`, `metrics.by_exit_reason`, and `metrics.by_market_mode`, but `NautilusPanel.jsx` renders only a 12-field scalar grid. Traders cannot inspect individual trades, export results, or read per-exit/per-mode breakdowns from the UI — they must dig into `results/*.json` by hand. Separately, the 6 nautilus frontend components have zero Vitest coverage, a gap surfaced by a UI audit. This change closes both: a pro-grade results UX and a component test baseline, with no impact on execution/fidelity paths.

## Scope

### In Scope
- **C1** Per-trade table: reuse `TradesDetailTable.jsx` as-is, fed `result.trades` (field names match exactly).
- **C2** Client-side export: "CSV Trades" + "JSON Metrics" buttons via Blob download (data already in browser).
- **C3** Collapsible "BY EXIT REASON" + "BY MARKET MODE" tables from `result.metrics`; optional extended scalars (sortino, avg_rr, avg_duration, total_fees). Optional additive `metrics.py` change to add `avg_pnl` to `by_market_mode`.
- **B** Vitest tests for 6 components: NautilusPanel, NautilusLivePanel, OHLCChart, TradesDetailTable, RollingMetricsBar, SignalLog.

### Out of Scope
- Trade pagination or a backend export endpoint (data is already client-side).
- Full NautilusPanel rewrite / component extraction (only if it crosses ~1400 lines).
- Any live-engine, execution, or fidelity-path change.

## First Slice & Deferred
First slice: C1 + C2 + C3 (with breakdown tables) and B in effort order (RollingMetricsBar, SignalLog, TradesDetailTable, NautilusPanel, OHLCChart, NautilusLivePanel). Deferred: `MetricBreakdowns.jsx` extraction; `by_convergence_score` table.

## Approach
- **C1/C3** Add collapsible `<details>` sections to NautilusPanel matching the existing ADVANCED pattern; reuse formatters from `formatNumber.js` (es-AR).
- **C2** `URL.createObjectURL(new Blob(...))` + `a.click()`; CSV header+rows from trades, JSON from metrics.
- **B** Follow ControlBar/CachePanel patterns; `vi.mock` recharts, `@tanstack/react-virtual`, and `useNautilusLive`.

## Affected Areas
| Area | Impact | Description |
|------|--------|-------------|
| `frontend/src/components/nautilus/NautilusPanel.jsx` | Modified | Trades section, breakdowns, export buttons |
| `frontend/src/components/nautilus/TradesDetailTable.jsx` | Reused | No code change |
| `frontend/src/components/nautilus/*.test.jsx` (×6) | New | Component tests |
| `backend_nautilus/backtest/metrics.py` | Modified (optional) | Additive `avg_pnl` in `by_market_mode` |

## Risks
| Risk | Likelihood | Mitigation |
|------|------------|------------|
| NautilusPanel grows large/hard to test | Med | Extract `ResultsSection.jsx` if needed; test in isolation |
| recharts/virtualizer in jsdom (width=0) | High | `vi.mock` both modules with stubs |
| `by_market_mode` lacks `avg_pnl` | Low | Drop column or one-line additive metrics.py change |

## Rollback Plan
Revert the NautilusPanel diff and delete new `*.test.jsx`; optional metrics.py change reverts independently (additive). No data migration, no API contract change.

## Dependencies
None — all data shapes confirmed in exploration; no new backend endpoints.

## Success Criteria
- [ ] Trades table renders `result.trades` with filter/sort.
- [ ] Export buttons produce valid CSV (trades) and JSON (metrics).
- [ ] BY EXIT REASON and BY MARKET MODE tables render from metrics.
- [ ] All 6 nautilus components have passing Vitest tests.
- [ ] `cd frontend && npm test` is green; no regressions; backend fidelity paths untouched.
