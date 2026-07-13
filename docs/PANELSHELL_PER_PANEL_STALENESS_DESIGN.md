# Design: Per-Panel Staleness in PanelShell (deferred follow-up S3)

**Status: RECOMMENDED DEFER.** This documents the current freshness landscape and the
minimal design to use *if/when* the follow-up is prioritized. Read the verdict first.

## Context

`PanelShell.tsx` (~line 98-108) dims every dockable panel's content off the single
global WS `connected` flag. The deferred follow-up asks for per-panel/per-indicator
staleness instead.

## Current Freshness Landscape (audited 2026-07-13)

| Signal | Kind | Where | Panels covered |
|---|---|---|---|
| Global `connected` | connection boolean | `useStore` (set by `useWebSocket.ts`) | all (via PanelShell + Header) |
| `DataAgeBadge` | **age-driven**, per-panel, 1s tick, thresholds 5s/30s | component-local, fed by last item's payload `timestamp` | AggressiveOrders (panel-aggressive, panel-whales), SignalsHistoryPanel, LiquidationsTable |
| `passiveLevelsStore.stale` | connection boolean in disguise — `markStale(!connected)` on WS open/close, **not** age-driven | `passiveLevelsStore.ts` + `useWebSocket.ts:398/425` | PassiveLevelsTable (panel-passive-levels) |
| `passiveLevelsStore.lastUpdateTs` | age data exists, unused for dimming | store | same |
| `oi.timestamp` | payload ts, unused for staleness | `useStore` | panel-oi |
| Everything else (~14 of 20 registry panels: VWAP, VP, CVD, delta, imbalance, absorption, DOM, OB depth, footprint, volume, trades, sweeps, trapped, depth-*) | **none** | `useStore.indicators.{general,orderflow,depth}` maps carry no per-key client timestamps | — |

Backend `FreshnessTracker` gates *signal triggers* server-side; it is not exposed
per-indicator over WS to the frontend today.

## Scope Verdict — honest assessment

**This is NOT a surgical fix for the general case.** A true per-panel staleness signal
requires per-domain `lastUpdateTs` instrumentation in the WS write path
(`useWebSocket.ts` handlers / `useStore` actions) for ~14 panels that have no timestamp
today — a hot-path, cross-cutting change. Additionally:

- **Cadence heterogeneity kills a single threshold.** OI polls at 60s, top-trader
  ratios at 5min, DOM at 100ms. A global 30s threshold would falsely dim OI/ratios
  as "stale" during normal operation. Per-panel thresholds = registry config sprawl.
- **Render budget.** An age-driven check needs a 1s tick per shell; naive
  implementation violates the ≤4 re-renders/s rule across ~20 panels.
- **Marginal user value.** `DataAgeBadge` already communicates per-panel age *more
  precisely* than opacity dimming, on the panels where freshness matters most. The
  global dim already satisfies the style-guide rule ("WS desconectado → opacity
  reducida"). The follow-up upgrades a satisfied rule, it does not fix a violation.

**Recommendation: DEFER.** Value does not justify the risk/effort now. If revisited,
use the minimal opt-in design below — it is additive and does not require the 14
uninstrumented panels to change.

## Minimal Design (only if prioritized later)

### Decision table

| Option | Tradeoff | Decision |
|---|---|---|
| Per-panel staleness selector registry, opt-in, fallback to global `connected` | only covers panels that already have timestamps; additive, zero behavior change elsewhere | **Chosen** |
| Instrument all store domains with `lastUpdateTs` | true coverage, but hot-path writes + threshold sprawl + big diff | Rejected (for now) |
| React context provided by each panel upward | inverted data flow, remount hazards across dnd-kit columns | Rejected |

### API

New file `frontend/src/hooks/usePanelStaleness.ts`:

```ts
// Registry: panelId -> { getTimestamp: () => number | null, staleMs?: number }
// Only panels with an existing timestamp register (aggressive, whales, signals,
// raw-liq, passive-levels, oi). Unregistered -> null entry.
export function usePanelStaleness(panelId: string): boolean {
  // 1. connected === false  -> always stale (preserves current behavior exactly)
  // 2. no registry entry    -> !connected (fallback — identical to today)
  // 3. entry present        -> stale = age > (entry.staleMs ?? 30_000)
  //    evaluated on a shared 1s interval; setState ONLY when the boolean flips
  //    (DataAgeBadge pattern, but boolean — respects the re-render budget)
}
```

`PanelShell.tsx` change (1 line semantic): replace
`opacity: connected ? 1 : 0.55` with `opacity: stale ? 0.55 : 1` where
`const stale = usePanelStaleness(panelId)`.

Timestamps read via existing store selectors (`useStore.getState()` inside the
interval, not subscriptions — avoids re-render on every tick):
`aggressiveOrders[0]?.timestamp`, `whaleOrders[0]?.timestamp`,
`signals.at(-1)?.ts`, `liquidations[0]?.timestamp`,
`passiveLevelsStore.lastUpdateTs`, `oi.timestamp` (staleMs: 150_000 for OI).

### Invariants

- `connected === false` ⇒ stale, always (never "fresh while offline" — same rule
  `computeFreshnessColor` enforces).
- Unregistered panel behavior is byte-identical to today.
- No changes under `frontend/src/components/robustness/**` (other agent's WIP) and
  no dependency on it.

### Testing

| Layer | What | How |
|---|---|---|
| Unit | pure `computeStale({connected, ts, now, staleMs})` | extract pure fn, table-driven (mirrors `computeFreshnessColor` tests) |
| Unit | fallback: unregistered panelId ⇒ tracks `connected` only | fake timers, flip `connected` |
| Component | `PanelShell` opacity flips on staleness, not on every tick | render, `vi.advanceTimersByTime`, assert single re-render per flip |
| Regression | existing `PanelShell.test.tsx` untouched and green | run suite + `npm run typecheck` |

## Threat Matrix

N/A — no routing, shell, subprocess, VCS/PR automation, executable-file
classification, or process-integration boundary.

## Open Questions

- [ ] Should OI-style slow feeds dim at all, or only show `DataAgeBadge`? (suggest: badge only)
- [ ] Is exposing backend `FreshnessTracker` state over WS the better long-term source? (bigger scope, backend change)
