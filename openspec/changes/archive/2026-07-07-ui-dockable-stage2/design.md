# Design: Complete Cross-Column Dockable Layout (UI Fase 2.1 — Stage 2)

## Technical Approach

Stage 1 made only **Column 5** dockable (order + resize, `rtb.workspace.v1`, `PanelShell`, dnd-kit). Stage 2 generalizes that model to ALL columns 1–5: every panel becomes a registry entry with a `defaultColumn`, a `placement` store maps each `panelId → {column, order, size}`, and dockable mode renders the 5 columns as dnd-kit multiple-containers so a panel can be dragged **between** columns and reordered/resized. `fixed` mode (default) renders **today's exact JSX untouched** — the hardcoded columns 1–4 stack and the Stage-1 col5 branch — so the byte-identical guarantee holds. All trading-critical machinery (deep-link anchors, focus mode, hotkeys, `colVisible`, ErrorBoundary, container queries) is preserved by keeping the same `data-col`/`id="panel-*"` contracts under both renders. CANÓNICO frontend only; zero backend, zero fidelity surface.

## Architecture Decisions

| Area | Choice | Alternatives rejected | Rationale |
|------|--------|-----------------------|-----------|
| Layout engine | dnd-kit **multiple-containers** (droppable per column + `SortableContext` per column) | react-grid-layout (Option B) | RGL is absolute x/y/w/h, kills the column shell, high risk to the fixed path. dnd-kit is already a dep, transform-based (no remount), and Stage 1 proved it under React 19.2. |
| Registry scope | ONE `PANEL_REGISTRY` describing all col1–5 panels | Per-column registries | Single source for defaults + migration + `columnForPanel`; mirrors Stage-1 shape, minimal churn. |
| Multi-instance panels | Distinct `panelId` + optional `props` per entry (Col1 = two `AggressiveOrders`: `panel-aggressive` th 0.01 / `panel-whales` th 1.0) | Reuse one entry | Placement is keyed by `panelId`; two instances need two stable ids and their own props/`storeKey`. |
| Placement shape | Flat `Record<panelId, {column, order, size?}>` | Per-column ordered arrays | Matches the proven defensive `Record` merge (colVisible/sizes), enables per-panel selectors, and makes v1→v2 migration and unknown-id dropping trivial. Array indices invalidate on cross-column move. |
| Persist key | **New** `rtb.workspace.v2` (v1 left intact) | Bump-in-place on v1 | v1 is order-only col5 data; reinterpreting it in place is unsafe. A new key keeps Stage-1 rollback readable and isolates corruption. |
| Fixed render | Literally **untouched** JSX; registry only feeds the DOCKABLE render | Route both modes through one render map | A trading terminal cannot risk the default path. Registry re-referencing the same components is acceptable "duplication"; parity is guaranteed because fixed JSX is not edited. |
| Resize eligibility | `sizing` kind gates the handle: `grow` resizable, `fixed` natural-height | Resize everything | Preserves heterogeneous behavior; `fixed` tables (percentiles/OB/volume/trades) keep intrinsic height. |

React 19: dnd-kit multi-container is hooks/context only — confirmed working (Stage 1 ships it on 19.2). No new deps.

## Data Flow

```
PANEL_REGISTRY ─┐
placement (v2) ─┼─► columnPanels(placement, n) ──► per-column sorted panelIds
colVisible ─────┘        │
                         ▼   (dockable mode)
   DndContext ─ droppable col-1..5 ─ SortableContext ─ PanelShell(useSortable)
        │ onDragOver → cross-column move (live)   │ resize handle (grow only)
        │ onDragEnd  → movePanel / reorderInColumn│ setSize (pointerup)
        └─────────────► rtb.workspace.v2 (localStorage) ◄─────────┘
```
`colVisible` still gates whole columns first; placement only orders/sizes the survivors. `columnForPanel(id)` derives from `placement[id].column` in dockable, from the static `PANEL_TO_COLUMN` map in fixed.

## File Changes

| File | Action | Description |
|------|--------|-------------|
| `frontend/src/config/panelRegistry.ts` | Modify | Add all col1–4 entries; new fields `defaultColumn`, `defaultOrder`, `sizing`, `minHeight`, optional `props`; full TS type. |
| `frontend/src/stores/workspaceStore.ts` | Modify | Placement model + `rtb.workspace.v2`; pure reducers `movePanel`/`reorderInColumn`/`setSize`/`reset`; defensive v1→v2 migration + merge. |
| `frontend/src/pages/TradingPage.tsx` | Modify | Dockable branch = 5 data-driven columns (multi-container dnd); fixed branch unchanged; `columnForPanel` placement-aware in dockable. |
| `frontend/src/components/layout/PanelShell.tsx` | Modify | `sizing`-aware: resize handle only for `grow`; docked-height fallback. |
| `frontend/src/stores/workspaceStore.test.ts` | Modify | Reducer + migration + corrupt/merge/reset tests. |
| `frontend/src/pages/TradingPage.test.tsx` | Create | Fixed-parity + placement→render (data-col/ids present). |

## Interfaces / Contracts

```ts
type SizingKind = 'grow' | 'fixed'
interface PanelDef {
  panelId: string; label: string; group: string
  Component: ComponentType<any>; props?: Record<string, unknown>
  defaultColumn: 1|2|3|4|5; defaultOrder: number
  sizing: SizingKind; minHeight?: number
  shell?: string            // col5 container-query classes (unchanged)
}
// rtb.workspace.v2
interface WorkspaceV2 {
  version: 2
  placement: Record<string, { column: number; order: number; size?: { height?: number } }>
}
```
**Load/merge:** try/catch JSON. `version===2` → merge against registry. Drop `panelId`s not in registry; any registry panel absent from storage falls back to its `defaultColumn`/`defaultOrder`; per-column `order` re-normalized to `0..n`; clamp `height` to `[MIN,MAX]`, drop non-finite. **Migration v1→v2** (when no v2, v1 present): col5 panels take their v1 relative `order` within column 5, v1 `sizes` → `placement.size`; every other panel → registry default. Corrupt/partial/legacy never throws → registry defaults. `reset()` removes v2 key, restores registry placement. Reducers are pure (no store dep, unit-testable like `reorderVisibleWithinFull`).

## Testing Strategy

| Layer | What | Approach |
|-------|------|----------|
| Unit (reducers) | `movePanel` cross-column, `reorderInColumn`, order re-normalize, `setSize` clamp, `reset` | Call pure fns directly; assert placement + persisted key. |
| Unit (load/migrate) | v1→v2 migration, corrupt/partial JSON, unknown ids dropped, missing panels default | Vitest + jsdom `localStorage`. |
| Component | Fixed render parity (unchanged); dockable placement→render carries `data-col`/`id="panel-*"` | RTL render both modes; assert DOM, not DnD physics. |

jsdom lacks pointer/layout for dnd-kit sensors → validate movement via reducers, keep DnD wiring thin.

## Sizing Semantics

Dockable: `grow` panels default to a docked height (`minHeight ?? DEFAULT_DOCK ≈ 360`; DOM/footprint carry `minHeight 280` so they stay usable), overridable by `placement.size.height`; `fixed` panels render natural height with no resize handle. Fixed mode keeps today's exact `flex` values.

## Performance

Stable `key={panelId}`; transform-based DnD (no remount of DomTable/AggressiveOrders/FootprintLive/SignalsHistory virtualized tables); per-panel size selector; memoized content cells; `onDragOver` mutates placement only on container change; persist once on `onDragEnd` / resize `pointerup`. Honors ≤4 re-renders/s.

## Migration / Rollout

Additive, default `fixed`. Rollback: flip mode / revert registry+store to Stage-1 shape; `rtb.workspace.v2` isolated, cannot affect `colVisible` or table visibility. No backend, no data migration.

## Size / Review Forecast

Registry ~120, store+migration+tests ~220, PanelShell ~80, TradingPage dockable render ~200, parity/render tests ~150 → **~770 lines**.
`Decision needed before apply: Yes` · `Chained PRs recommended: Yes` · `400-line budget risk: High`.
Deliver as **one feature branch, commit per slice** (user wants a single worktree, NOT stacked PRs): (1) registry-for-all, (2) placement store + v1→v2 migration + reducer tests, (3) `PanelShell` sizing-aware resize, (4) TradingPage dockable multi-container render + behavior preservation, (5) fixed-parity wiring + reset + component tests.

## Open Questions

- None blocking. Empty-column drop resolved (column droppable id is a valid `over` target). Post-design `judgment-day` recommended given the load-bearing fixed path.
