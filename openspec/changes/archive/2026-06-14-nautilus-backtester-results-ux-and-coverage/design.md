# Design: Nautilus Backtester Results UX & Test Coverage

## Technical Approach

Extend the existing `isDone && result` results block in `NautilusPanel.jsx` (line 974) with three additive, collapsible sections — TRADES, BY EXIT REASON, BY MARKET MODE — plus two export buttons. Reuse `TradesDetailTable.jsx` as-is. Move the pure export serialization into a tiny unit-testable util. Add Vitest coverage for all 6 nautilus components using the established `vi.mock` + `mockFetch` patterns. One additive, non-fidelity backend line in `metrics.py`. No execution/fidelity/live-engine path is touched.

## Architecture Decisions

| # | Decision | Choice | Rejected | Rationale |
|---|----------|--------|----------|-----------|
| 1 | Trades table | Reuse `TradesDetailTable` as-is, pass `result.trades`, wrap in a `<details>` with a fixed-height container (the component already self-scrolls at ~440px) | Build lightweight inline table | Field names match trades.json exactly; virtualization + filter + sort already built; zero new component code |
| 2 | Export | Client-side `Blob` + `URL.createObjectURL` + `a.click()`, with pure serializers in `frontend/src/utils/exportNautilus.js` | Backend `trades.csv` endpoint; inline serializers in panel | Data already in browser; a tiny util keeps CSV/JSON logic unit-testable without driving the panel state machine |
| 3 | Breakdowns | Inline collapsible `<details>` tables reading `result.metrics.by_exit_reason` / `by_market_mode`, styled like the existing ADVANCED `<details>` (line 834) | Dedicated `MetricBreakdowns.jsx` | Matches existing pattern; no new file; under size threshold |
| 4 | `by_market_mode.avg_pnl` | ADD the one-line additive field in `metrics.py` (line ~204) | Drop the column; client-side derive | Additive aggregate, deterministic from trades, does NOT touch signals/execution/throttling — fidelity-neutral. Gives parity with `by_exit_reason` columns |
| 5 | Panel testability | KEEP monolith (option a) + extract ONLY pure export helpers to a util | Extract `ResultsSection.jsx` (option b) | Projected size ~1230 lines stays under the proposal's 1400 extraction threshold. The state-machine test (`NautilusPanel.test.jsx`) must exist regardless; the util extraction captures the real testability win (pure CSV/JSON) without an out-of-scope refactor. Pragmatic for a local tool |

## Data Flow

    /result fetch (line 418) ──→ result state ──→ isDone block (line 974)
                                      │
            ┌─────────────────────────┼──────────────────────────┐
            ▼                         ▼                            ▼
    TradesDetailTable           breakdown <details>        export buttons
    (result.trades)         (result.metrics.by_*)     exportNautilus.js → Blob → download

## File Changes

| File | Action | Reason |
|------|--------|--------|
| `frontend/src/components/nautilus/NautilusPanel.jsx` | Modify | Add TRADES section, BY EXIT REASON / BY MARKET MODE `<details>` tables, EXPORT CSV / EXPORT JSON buttons; import TradesDetailTable + export util |
| `frontend/src/utils/exportNautilus.js` | Create | Pure serializers `tradesToCsv` / `metricsToJson` + `downloadBlob` side-effect helper |
| `backend_nautilus/backtest/metrics.py` | Modify | Add `avg_pnl` to `by_market_mode` dict (additive, ~line 204) |
| `frontend/src/utils/exportNautilus.test.jsx` | Create | Unit test serializers |
| `frontend/src/components/nautilus/RollingMetricsBar.test.jsx` | Create | Presentational render assertions |
| `frontend/src/components/nautilus/SignalLog.test.jsx` | Create | Render + expand interaction |
| `frontend/src/components/nautilus/TradesDetailTable.test.jsx` | Create | Filter/sort logic; `vi.mock` react-virtual |
| `frontend/src/components/nautilus/NautilusPanel.test.jsx` | Create | fetch state machine idle→running→done; trades/export/breakdowns visible |
| `frontend/src/components/nautilus/OHLCChart.test.jsx` | Create | `vi.mock('recharts')` stub; props render |
| `frontend/src/components/nautilus/NautilusLivePanel.test.jsx` | Create | `vi.mock('../../hooks/useNautilusLive')` synthetic state; section structure |

## Interfaces / Contracts

```js
// frontend/src/utils/exportNautilus.js
// CSV column order = trades.json schema order (exact):
const TRADE_COLUMNS = ['id','strategy_name','direction','entry_time','entry_price',
  'exit_time','exit_price','exit_reason','pnl_gross','pnl_net','pnl_pct',
  'duration_seconds','max_favorable','max_adverse','convergence_score',
  'market_mode','position_size_usdt','leverage','is_partial']

export function tradesToCsv(trades = []): string      // header + CRLF rows; null→'' ; commas/quotes escaped
export function metricsToJson(metrics = {}): string    // JSON.stringify(metrics, null, 2)
export function downloadBlob(filename, content, mime): void  // Blob + createObjectURL + a.click + revoke
```

```python
# backend_nautilus/backtest/metrics.py — by_mode dict
by_mode[mode] = {
    "trades": len(mode_trades),
    "win_rate": len(mode_winners) / len(mode_trades) * 100,
    "total_pnl": sum(t.pnl_net for t in mode_trades),
    "avg_pnl": sum(t.pnl_net for t in mode_trades) / len(mode_trades),  # additive
}
```

Export CSV uses raw numeric values (machine-readable), NOT European display format. Breakdown tables on screen use es-AR formatters (`formatNumber.js`).

## Testing Strategy

| Layer | What | Approach |
|-------|------|----------|
| Unit | `tradesToCsv` / `metricsToJson` | Direct calls; assert header order, escaping, empty-array, null handling |
| Component | RollingMetricsBar, SignalLog | Render with props; assert formatted values, colors, expand toggle |
| Component | TradesDetailTable | `vi.mock('@tanstack/react-virtual', () => ({ useVirtualizer: () => ({getTotalSize:()=>0, getVirtualItems:()=>[], measureElement:()=>{}}) }))`; assert filter/sort wiring |
| Component | OHLCChart | `vi.mock('recharts')` stubbing ResponsiveContainer→children, LineChart→`<div>`; pass bars/indicators |
| Component | NautilusPanel | `global.fetch = vi.fn` URL dispatcher (strategies/run/status/result); `findByText` through idle→running→done; assert trades table, export buttons, breakdown tables render |
| Component | NautilusLivePanel | `vi.mock('../../hooks/useNautilusLive')` returning synthetic `{state, isConnected}`; render children normally; assert section layout |

## Migration / Rollout

No migration. UI sections are additive; `metrics.py` change is additive (old metrics.json without `avg_pnl` simply renders blank). Rollback = revert panel diff + delete new test/util files; metrics.py reverts independently.

## Open Questions

- None blocking. `by_convergence_score` table is deferred per proposal.
