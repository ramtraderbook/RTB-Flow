# Design: Dockable Trading Layout (UI Fase 2.1)

## Technical Approach

Stage 1 turns the already array-driven **Column 5** into an opt-in dockable surface: drag-to-reorder + vertical resize, persisted to a new isolated `localStorage` key. A `workspaceMode: 'fixed' | 'dockable'` flag (default `fixed`) gates it. `fixed` renders **the exact current JSX path** (`COLUMN5_TABLES.filter(...).map(<Col5TableCell/>)`) untouched — zero visual/behavioral diff when off. A `PanelShell` wrapper + a thin panel-registry (derived from `COLUMN5_TABLES`) are the foundation so columns 1–4 can migrate LATER without rework. No backend, no fidelity surface, no change to `colVisible` or `visibleTables` behavior. Satisfies the proposal's phased path (option A) and defers cross-column docking (Stage 2).

## Architecture Decisions

| Area | Choice | Alternatives rejected | Rationale |
|------|--------|-----------------------|-----------|
| Reorder lib | `@dnd-kit/core` + `@dnd-kit/sortable` + `@dnd-kit/utilities` | `react-grid-layout`; CSS-only | RGL is absolute-position grid → needs cols 1–4 refactor + x/y/w/h store now (Stage 2 scope, high risk). dnd-kit is headless, a11y/keyboard sensors built in, transform-based (no remount), small, tree-shakeable, loaded only in dockable mode. Cleanly extends to cross-column later (multi-container sortable). |
| Resize | Native per-panel handle writing `height` px + `ResizeObserver` persistence | RGL resize; `react-resizable` | col5 is a vertical flex list — only `height` matters. A CSS handle + clamp avoids a second dependency; no absolute grid needed. |
| `workspaceMode` location | Add to **`uiStore`** | New field in workspaceStore | It is a global dashboard mode alongside `colVisible`; reuses uiStore's proven persist/merge pattern and its `rtb.dashboard.colVisible.v1` sibling. workspaceStore stays purely about order/size data. |
| Persist key | New isolated `rtb.workspace.v1` | Extend existing keys | Reversible/removable; corrupt data can't break visibility or presets. |
| Fixed path | Conditional branch, not a rewrite | Always wrap in PanelShell | Guarantees byte-identical fixed render; PanelShell only mounts in dockable mode. |

React 19 compat: dnd-kit peer is `react >=16.8`; works with 19 (hooks/context only, no legacy lifecycles). Add: `@dnd-kit/core@^6.3.1`, `@dnd-kit/sortable@^8.0.0`, `@dnd-kit/utilities@^3.2.2`.

## Data Flow

```
COLUMN5_TABLES (registry) ──┐
visibleTables (col5 state) ─┼─► visible+revealed panels
revealedIds (stagger) ──────┘        │
                                     ▼   (dockable mode only)
workspaceStore.order  ──► sort ──► PanelShell(useSortable) ──► drag end → reorder(order)
workspaceStore.sizes  ──► height ──► resize handle → clampSize(panelId,h) [on pointerup]
                                     │
                              rtb.workspace.v1 (localStorage)
```
Order/size **layer on top of** visibility: dockable path still filters by `visibleTables[t.id] && revealedIds.has(t.id)` first, THEN orders the survivors and applies height. Unknown/hidden ids are simply not rendered.

## File Changes

| File | Action | Description |
|------|--------|-------------|
| `frontend/src/stores/workspaceStore.ts` | Create | Zustand store: `order`, `sizes`, `reorder`, `setSize`, `reset`; `rtb.workspace.v1` load/merge/persist. |
| `frontend/src/stores/uiStore.ts` | Modify | Add `workspaceMode` + `setWorkspaceMode`/`toggleWorkspaceMode`, persisted like `colVisible`. |
| `frontend/src/components/layout/PanelShell.tsx` | Create | Sortable wrapper: drag handle + title + resize handle; wraps existing panel content. |
| `frontend/src/config/panelRegistry.ts` | Create | Re-export `COLUMN5_TABLES` as `PANEL_REGISTRY` + `defaultOrder()` helper (foundation for cols 1–4). |
| `frontend/src/pages/TradingPage.tsx` | Modify | Add dockable branch for col5 (`DndContext`/`SortableContext`) + "Reset layout" control; fixed branch unchanged. |
| `frontend/package.json` | Modify | Add three `@dnd-kit/*` deps. |
| `frontend/src/stores/workspaceStore.test.ts` | Create | Persist/merge/clamp/reset/corrupt + reorder reducer tests. |

## Interfaces / Contracts

```ts
// rtb.workspace.v1
interface WorkspaceState {
  version: 1
  order: string[]                          // panelId order (stable ids from registry)
  sizes: Record<string, { height?: number }>
}
```
Defensive load (mirror uiStore): try/catch JSON; if `version !== 1` → defaults; drop ids not in registry; append new registry ids at end with no size; clamp `height` to `[MIN=120, MAX=1200]`, drop non-finite. Keys use the registry `panelId` (`panel-cvd`, …), NOT the short `id`. `reset()` clears the key and restores `defaultOrder()`.

## Testing Strategy

| Layer | What | Approach |
|-------|------|----------|
| Unit (store) | load default, merge (drop unknown / append new), clamp size, corrupt JSON, `reorder`, `reset` | Vitest + jsdom `localStorage`; call actions directly, assert state + persisted key. |
| Unit (helper) | `arrayMove` reorder + `applyOrder(visible, order)` purity | Test the reducer/util directly — do NOT simulate pixel drags. |
| Component | PanelShell renders drag+resize handles in dockable; fixed branch shows no handles | RTL render; assert DOM, not DnD physics (jsdom lacks pointer/layout for dnd-kit sensors). |

Note: dnd-kit exposes no reliable jsdom drag simulator; validate reorder via the pure `reorder(order, from, to)` reducer, keeping DnD wiring thin.

## Performance

- Drag uses dnd-kit `transform` (CSS translate) — **no re-mount**, `@tanstack/react-virtual` tables keep their scroll/measurement.
- Keep `Col5TableCell` `memo`; PanelShell wraps it but passes the same stable `t`. Panels select size via a **per-panelId selector** (`useWorkspaceStore(s => s.sizes[id])`) so a resize of one panel does not re-render siblings.
- Persist size **on `pointerup`** (debounced), never per pointermove — avoids write/render storms and honors the ≤4 re-renders/s guidance. Order writes once on `onDragEnd`.

## Migration / Rollout

No data migration. Additive, default-off. Rollback: set/remove `workspaceMode` (fixed render returns), delete `workspaceStore`, `PanelShell`, `panelRegistry`, the `@dnd-kit/*` deps and new tests; `rtb.workspace.v1` is an isolated key. Dark-theme tokens (`--color-panel`, `--color-border`, `--color-focus-ring`) reused for the shell chrome; Tailwind-inline convention preserved.

## Size / Review Forecast

Store ~90, PanelShell ~90, registry ~25, uiStore ~20, TradingPage branch ~90, tests ~90 → **~400–430 lines**. Slightly at budget; if it exceeds, split: **Slice 1** = workspaceStore + uiStore flag + tests (mergeable, no UI); **Slice 2** = PanelShell + TradingPage dockable branch. `400-line budget risk: Medium`.

## Open Questions

- None blocking. Cross-column drag confirmed **out of scope** (Stage 2).
