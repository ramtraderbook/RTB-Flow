# ui-dockable-stage2 — apply progress

## Judgment-day fixes (round 1)

Applied by the judgment-day fix agent against the verify-report + two blind
judges' converged findings. Gates: `npm run typecheck` (zero errors) and
`npm test` (all green). Both pass — see summary at the end.

### B1 (CRITICAL) — Branch did not typecheck — FIXED

Root cause: an inert Stage-1 col5-only dnd sub-branch (`handleCol5DragEnd`,
`workspaceOrder`/`reorderWorkspace` reads off a removed store API, the dead
`workspaceMode === 'dockable'` ternary inside the fixed-mode col5 `<div>`,
and the `col5DndSensors`/`dockableCol5Panels` scaffolding feeding it) was
left in `TradingPage.tsx` referencing `reorderVisibleWithinFull` and
`s.order`/`s.reorder`, both deleted in Slice 2.

Fix: deleted the entire dead sub-branch. Fixed-mode column 5 now renders
ONLY the plain non-dockable list (mode toggle + visibility picker + the
`COLUMN5_TABLES.filter(...).map(Col5TableCell)` list) — no dnd, no
`DndContext`/`SortableContext` in fixed mode, matching the parity guard.

`columnForPanel` now returns `ColumnId | null` (`uiStore`'s `1|2|3|4|5`
union, newly exported) instead of `number | null`, and `showColumn`'s
signature is satisfied without a cast at the call site.

Result: `npm run typecheck` — 0 errors (previously 5).

### B2 (CRITICAL) — Cross-column move into column 5 could vanish a panel — FIXED

Root cause: `DockableColumn`'s `filterIds` (column 5 only) was applied
against `d.id ?? d.panelId`. Column-5-native panels declare a short `id`
(the `visibleTables`/`TableVisibilityPicker` key); panels dragged in from
columns 1-4 have NO `id`, so the filter fell back to checking
`visibleTables[panelId]`, which is always `undefined` for a non-col5-native
id → falsy → filtered out of BOTH the render and the (already-committed)
persisted placement. The panel was invisible and effectively lost until a
manual `localStorage` edit or reset.

Fix: `filterIds` is now applied ONLY to panels that declare `id` (i.e.
column-5-native, visibility-toggleable panels): `d.id === undefined ||
filterIds(d.id)`. A panel without an `id` (any col1-4 panel) always renders
wherever `placement` puts it. Verified round-trip col2 -> col5 -> col2, and
col5-native panel -> col1, in both `workspaceStore.test.ts` (pure) and
`TradingPage.test.tsx` (render-level, new `describe('TradingPage — B2:
cross-column drag never loses a panel')` block).

### B3 (HIGH) — "Restablecer diseño" not durable across reload — FIXED

Root cause: `reset()` removed only `rtb.workspace.v2`. If a Stage 1
`rtb.workspace.v1` value was still on disk, the next `load()` (a real
browser reload) fell through to the v1 migration branch and resurrected the
old Stage-1 order, silently undoing the reset.

Fix: `reset()` now clears BOTH `rtb.workspace.v1` and `rtb.workspace.v2`.
With neither key present, `load()` always falls through to pure registry
defaults. New test: `workspaceStore.test.ts` — "is durable across reload
even when a Stage 1 v1 value is present (B3)" (reset, then re-import the
module fresh to simulate a reload, assert registry defaults).

### B4 (MEDIUM) — Fixed mode wrote storage — FIXED

Root cause: `load()` (run once at module import, regardless of
`workspaceMode`) eagerly called `persist(migrated)` on a v1->v2 migration,
so the mere act of importing `workspaceStore.ts` wrote `rtb.workspace.v2`
even when the user was in `fixed` mode and had never touched a mutator.

Fix: `load()` still computes the migrated placement in memory for reads,
but no longer persists it. The write now only happens the first time an
actual mutator runs (`movePanel`/`reorderInColumn`/`setSize`/`persistNow`)
— which in practice only happens from the dockable-mode drag handlers, so
`fixed` mode never mutates `localStorage`. Adjusted the pre-existing v1->v2
migration test (which asserted an immediate v2 write) to drop that
assertion, and added a dedicated test: "does NOT persist v2 on load alone
(B4) — only once a mutator runs".

### H1 (HIGH) — Reorder/drop correctness with whole-column droppables — FIXED

Root cause: with `closestCenter`, `over` frequently resolves to a COLUMN's
own droppable (`col-N`) rather than a sibling panel (near-edge same-column
drops, or any drop onto an empty column). The old handlers only ever looked
up `over.id` among sibling PANEL ids, so a `col-N` over id resolved to
`findIndex(...) === -1`, silently discarding the reorder/move.

Fix: adopted dnd-kit's multi-container collision chain — `pointerWithin` →
`rectIntersection` → `closestCorners` fallback (`collisionDetectionStrategy`
in `TradingPage.tsx`) — plus explicit `over.id === 'col-N'` handling in the
new pure `resolveDragMove` (see H2): treated as "drop at the end of column
N" (same-column: last full-list index; cross-column: append,
`siblings.length`). Covered by dedicated `resolveDragMove` tests for
over-a-sibling, over-a-column-container (same- and cross-column), and
over-an-empty-column.

### H2 (HIGH) — Real drag handlers had zero direct coverage — FIXED

Extracted the target-resolution logic into a pure, exported function,
`resolveDragMove(placement, colVisible, activeId, overId)`, next to
`movePanel`/`reorderInColumn` in `workspaceStore.ts` (plus a small
`orderedPanelIds` helper it and `DockableColumn` both use). `TradingPage.tsx`'s
`handleDragEnd` is now a thin adapter that calls `resolveDragMove` and
dispatches to `reorderInColumnAction`/`movePanelAction`.

Unit-tested directly in `workspaceStore.test.ts` (`describe('workspaceStore
— resolveDragMove (H1/H2 pure target resolution)')`): over a sibling
(same-column reorder), over a panel in a different column (cross-column
move), over the column's own droppable (`col-N`, both same- and
cross-column), over an empty column, drop-on-self (no-op/null), unknown
active panel (null), unresolvable `over` id (null), and `colVisible`-gated
target column.

### H3 (MEDIUM) — Heavy virtualized tables remounted mid-drag — FIXED (preferred option: DragOverlay)

Root cause: `onDragOver` used to commit a live cross-column `placement`
reflow (`movePanelAction(..., { skipPersist: true })`) on EVERY hover frame,
reparenting the dragged panel's real React subtree into a different
column's JSX tree — remounting `DomTable`/`FootprintLiveTable`/
`AggressiveOrders`/`SignalsHistoryPanel` mid-drag and losing scroll/
virtualization state.

Fix (preferred, per the fix brief): removed the `onDragOver` handler and
its live reflow entirely. Added a dnd-kit `DragOverlay` rendering a
lightweight visual clone (`DragOverlayGhost` — drag glyph + label only, NOT
the real `Component`, to avoid double-mounting/duplicate WS subscriptions)
that follows the pointer during the drag. ALL placement mutation now
happens exactly once, on `onDragEnd`, via `resolveDragMove` — the real
panel subtree never moves (and is therefore never remounted) until the
drop is final. `PanelShell`'s existing `isDragging ? 0.5 : 1` opacity dims
the source item in place during the drag, matching the overlay-follows-
cursor pattern.

Trade-off noted: this drops the "live gap opens in the target column while
hovering" preview (the target column only shows the moved panel after
drop) in exchange for zero remounts and simpler, more reliable state
management. Correctness (no panel loss, no remount) was prioritized over
that preview per the fix brief ("Preserve correctness").

### H4 (MEDIUM) — Store-wide subscription in DockableColumn — FIXED

Root cause: `DockableColumn` did `useWorkspaceStore((s) => s.placement)` —
the WHOLE placement map — so any drag/resize anywhere re-rendered all 5
columns (new object reference on every mutation).

Fix: `DockableColumn` now subscribes to a shallow-compared, column-scoped
slice via `useShallow` (`zustand/react/shallow`) wrapping the new
`orderedPanelIds(placement, colVisible, column)` helper — just that
column's ordered panelId array. A drag/resize on another column produces a
new `placement` object but (usually) the SAME id-array *content* for this
column, so `useShallow` short-circuits the re-render for unaffected
columns. `PanelDef` lookups (for `Component`/`props`/`sizing`) are done in
a `useMemo` keyed off the now-stable `panelIds` array.

### M/L — reviewed

- **`WorkspaceModeToggleButton` tooltip**: already accurate — its `title`
  reads "Habilitar mover, reordenar y redimensionar paneles entre columnas"
  (workspace-wide, not col5-only). No change needed; documented here so the
  item isn't silently dropped.
- **`persist()` swallowing a `localStorage` throw**: added a test
  (`workspaceStore.test.ts` — "persist() swallows a localStorage throw")
  that mocks `Storage.prototype.setItem` to throw and asserts `setSize`
  does not propagate the error.

### Gate results

```
npm run typecheck   -> 0 errors
npm test            -> 37 files, 333 tests, all green (baseline 37/314; +19 new tests)
```

## Judgment-day fixes (round 2 / polish)

Final polish pass against 2 confirmed non-blocking items from the re-judge.
Gates: `npm run typecheck` (zero errors) and `npm test` (all green). Both
pass — see summary at the end.

### P1 (MEDIUM-LOW) — Picker/visibility consistency for a relocated col5 panel — FIXED

Root cause: `filterIds` (the `visibleTables`/`revealedIds` gate) was only
ever passed to the column-5 `DockableColumn`. After B2's fix, a col5-native
panel dragged into column 1-4 rendered there unconditionally — the "Tablas"
picker toggle for that panel was ignored while it lived outside column 5,
so unticking it left it visible (picker count wrong) and dragging it back
into column 5 while unticked made it disappear on drop.

Fix: hoisted the predicate into a single memoized `col5PanelVisible =
useMemo(() => (id) => !!visibleTables[id] && revealedIds.has(id),
[visibleTables, revealedIds])` and pass it as `filterIds` to ALL FIVE
`DockableColumn`s, not just column 5. `DockableColumn`'s existing gate
(`d.id === undefined || filterIds(d.id)`) already only applies the
predicate to defs that DECLARE a registry `id` (col5-native panels) — col1-4
native panels (no `id`) are untouched, so this widening is safe. Net effect:
a col5 panel's visibility now follows it to wherever it's docked, and the
picker count always matches what's actually rendered.

New test in `TradingPage.test.tsx` (`describe('TradingPage — P1: picker
visibility follows a relocated col5 panel')`): move `panel-vp` to column 2,
untick "Volume Profile" in the picker → not rendered anywhere + picker count
drops to 3/15; re-tick → renders back in column 2 (waits for the staggered
`revealedIds` mount, same pattern as the existing deep-link test).

### P2 (LOW) — Drop re-render fan-out + stale comment — FIXED

Root cause: `TradingPage` held a reactive `useWorkspaceStore((s) =>
s.placement)` subscription to the WHOLE placement map, used only by the
drag handlers (`handleDragEnd`) and the deep-link effect (`columnForPanel`)
— both event-driven, not render-driven. Combined with `DockableColumn` not
being memoized, every drop re-rendered `TradingPage` and, through props, all
5 `DockableColumn`s — even though each column already reads its own
`useShallow`-scoped slice (H4).

Fix: removed the reactive `placement` subscription entirely; `handleDragEnd`
and the deep-link effect now read `useWorkspaceStore.getState().placement`
on demand, at event time. Wrapped `DockableColumn` in `React.memo`. The
`filterIds` prop passed to every column is now the same stable
`col5PanelVisible` reference (memoized per P1 above), so `React.memo`'s
shallow prop comparison actually short-circuits for unaffected columns.
Corrected the surrounding comments to describe the new (accurate) data flow
instead of the old "read here only for handlers" phrasing that no longer
matched a component-level `useState`/subscription. Behavior is unchanged —
verified by the full existing drag/move/deep-link/focus-mode test suite,
all still green.

### Gate results (round 2)

```
npm run typecheck   -> 0 errors
npm test            -> 37 files, 334 tests, all green (round-1 baseline 37/333; +1 new P1 test)
```
