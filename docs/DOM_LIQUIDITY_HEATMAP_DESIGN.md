# LiquidityHeatmap — Design (Phase 1, DOM professional viz)

**Scope:** additive frontend-only. No backend, no signal engine, no backtest fidelity impact.
Adds a price×time liquidity heatmap (Bookmap/Elenchev style) as a 3rd tab in the DOM panel.

## Data source (decision)
No REST endpoint returns a price×time depth matrix. To keep blast radius minimal and avoid
touching backend (fidelity-sensitive, other agents own depth backend), the heatmap builds a
**client-side ring buffer** from the live `dom_update` WebSocket feed already consumed via
`useStore.s.dom` (`{bids:[[p,q]], asks:[[p,q]]}`) + `s.price.last`.

- Cold-start: empty state ("Accumulating liquidity…") until the buffer fills. Acceptable for a
  live monitoring tool.
- No WebSocket handler edit: the heatmap subscribes to `s.dom` via `useStore.subscribe`.
- Historical backfill (new backend route over `depth_history.db`) is explicitly OUT of scope —
  noted as future work.

## Components
1. `frontend/src/hooks/useDepthHistory.ts`
   - Subscribes to `useStore` `s.dom` + `s.price.last` via `useStore.subscribe`.
   - Throttled sampling: at most one column per `sampleIntervalMs` (default 1000ms).
   - Per sample: bucket bids/asks by `bucketSize` ($100/$250) into `Map<priceBucket,{bid,ask}>`.
   - Bounded ring buffer of `maxCols` columns (oldest dropped). Stored in a ref; component
     re-renders at most every `sampleIntervalMs` (no per-tick React churn).
   - Returns `{ columns, priceMin, priceMax, maxQty }` snapshot for drawing.
2. `frontend/src/components/LiquidityHeatmap.tsx` (repo's FIRST canvas component)
   - Canvas 2D, DPR-scaled, `ResizeObserver` for responsive redraw.
   - Rows = price buckets (y), auto-centered on current price; cols = time (x, newest right).
   - Cell intensity = resting qty; bids `--color-dom-bid #3b82f6`, asks `--color-dom-ask #f43f5e`.
   - Color scale toggle: log (default) / linear.
   - Left price-axis labels (European number format), current-price line.
   - Controls: window (→ maxCols), bucket size, color scale. localStorage prefs
     (`rtbflow_liquidity_heatmap_*`) following `OrderBookChangesTable` pattern.
   - Stale handling: dim when `!connected`. Empty state while buffer fills.
3. `frontend/src/components/DomPanel.tsx`: add `{key:'heatmap',label:'LIQUIDITY'}` tab + render.

## Tests (`LiquidityHeatmap.test.jsx`, Vitest, DomTable.test.jsx pattern)
- jsdom canvas is a stub → assert container/empty-state/controls/tab, not pixels.
- Seed `useStore.setState(...)`; assert empty state with no data; assert controls render;
  assert DomPanel exposes the LIQUIDITY tab.

## Non-goals (this session)
- Aggressive-trade delta overlay (future).
- Backend historical backfill endpoint (future, fidelity-sensitive).
- Any Nautilus/backtest change.

## Known limitations (v1)
- **Event-time columns, not wall-clock.** Columns are appended when a `dom_update` sample is
  taken (≥1 per `sampleIntervalMs`), not on a uniform time axis. During a WS reconnect gap no
  columns are appended, so the gap renders as temporally-adjacent columns rather than a visible
  time hole. Future work: timestamp-based x-axis with explicit gap shading.
- **1s sampling aliases sub-second flicker.** Spoofing/pulling behavior that appears and
  disappears within a single sample window is invisible to the heatmap by design — it only sees
  whatever the book looks like at the sampled instant.
- **Global maxQty normalization.** Color intensity normalizes against the single largest resting
  qty across all visible cells, so one mega-wall can flatten the visual contrast of otherwise
  normal liquidity nearby. The log color scale (default) mitigates but does not eliminate this.
- **Buffer persists for the app's lifetime by design.** The ring buffer lives in a module-level
  singleton (not component state) so it survives DOM-panel tab switches and window/bucket control
  changes without re-accumulating. It only resets on a genuine re-aggregation (bucket size change)
  or a full page reload — there is no explicit "clear history" affordance in v1.
