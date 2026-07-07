# Tasks: Dockable Trading Layout (UI Fase 2.1)

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | ~400–430 (store ~90, PanelShell ~90, registry ~25, uiStore ~20, TradingPage branch ~90, tests ~90) |
| 400-line budget risk | Medium |
| Chained PRs recommended | No — single PR on the feature branch, split into 2 logical commits (Slice 1 / Slice 2) |
| Suggested split | Slice 1 (store + flag + tests, no UI, independently mergeable) → Slice 2 (PanelShell + TradingPage dockable branch + UI tests) |
| Delivery strategy | single-pr (user merges manually) |
| Chain strategy | not needed unless line count exceeds 430 during apply; if so, ship Slice 1 as its own commit first and pause before Slice 2 |

Decision needed before apply: No
Chained PRs recommended: No
400-line budget risk: Medium — if Slice 2 alone pushes the diff past 400, defer Vitest coverage for PanelShell interaction tests to a follow-up commit on the same branch (store tests are non-negotiable, already in Slice 1).

---

## Suggested Work Units

| Unit | Goal | Likely commit | Notes |
|------|------|----------------|-------|
| 1 | Slice 1 — dependency + workspaceStore + uiStore flag + store tests | Commit 1 (`feat(ui-dockable-layout): add workspace store + mode flag`) | No UI change, independently mergeable, `fixed` behavior untouched |
| 2 | Slice 2 — PanelShell + panelRegistry + TradingPage dockable branch + Reset control + UI tests | Commit 2 (`feat(ui-dockable-layout): dockable column 5 UI`) | Depends on Unit 1 |

---

## Slice 1 — Store + Flag (no UI, independently mergeable)

- [x] 1.1 In `frontend/package.json`, add dependencies `@dnd-kit/core@^6.3.1`, `@dnd-kit/sortable@^8.0.0`, `@dnd-kit/utilities@^3.2.2`. Run `cd frontend && npm install` and confirm no peer-dependency conflict errors with React 19.
- [x] 1.2 Create `frontend/src/config/panelRegistry.ts`: re-export `COLUMN5_TABLES` (imported from `TradingPage.tsx` or hoisted to a shared location if `TradingPage.tsx` does not already export it — extract the existing `COLUMN5_TABLES` array literal into this new file and import it back into `TradingPage.tsx` to avoid duplication) as `PANEL_REGISTRY`, and add a `defaultOrder(): string[]` helper that returns `PANEL_REGISTRY.map(t => t.panelId)`.
- [x] 1.3 Create `frontend/src/stores/workspaceStore.ts` — Zustand store implementing the `WorkspaceState` interface from design.md:
  ```ts
  interface WorkspaceState {
    version: 1
    order: string[]
    sizes: Record<string, { height?: number }>
  }
  ```
  - Persist key: `rtb.workspace.v1`.
  - `MIN = 120`, `MAX = 1200` height clamp constants.
  - Load function mirrors `uiStore`'s `loadColVisible` pattern: try/catch `JSON.parse`; if parse fails or `version !== 1` → return defaults (`order = defaultOrder()`, `sizes = {}`); drop any `order`/`sizes` entries whose panelId is not in `PANEL_REGISTRY`; append any `PANEL_REGISTRY` panelIds missing from `order` at the end; drop non-finite `height` values; clamp remaining `height` to `[MIN, MAX]`.
  - Actions: `reorder(order: string[])` — sets `order`, persists; `setSize(panelId: string, height: number)` — clamps, updates `sizes[panelId]`, persists; `reset()` — clears `localStorage.removeItem('rtb.workspace.v1')`, resets state to `{ version: 1, order: defaultOrder(), sizes: {} }`.
  - Export a pure helper `reorderArray(order: string[], from: number, to: number): string[]` (array-move reducer, no store dependency) so it is independently unit-testable per design's Testing Strategy.
- [x] 1.4 In `frontend/src/stores/uiStore.ts`, add `workspaceMode: 'fixed' | 'dockable'` to the store state (default `'fixed'`) plus `setWorkspaceMode(mode)` and `toggleWorkspaceMode()` actions, persisted under its own key `rtb.dashboard.workspaceMode.v1` following the exact same `load`/`persist` pattern already used for `colVisible` (see `loadColVisible`/`persist` in the current file).
- [x] 1.5 Create `frontend/src/stores/workspaceStore.test.ts` (Vitest + jsdom `localStorage`) covering:
  - default load produces `order = defaultOrder()`, `sizes = {}` when `rtb.workspace.v1` is absent (maps to R5).
  - corrupt JSON in `rtb.workspace.v1` falls back to defaults without throwing (maps to R5, scenario "corrupt JSON falls back to defaults").
  - unknown panel ID present in stored `order`/`sizes` is dropped on load (maps to R5, scenario "unknown panel ID is ignored").
  - a panelId present in `PANEL_REGISTRY` but absent from stored `order` is appended with default size (maps to R5, scenario "new panel appears with defaults").
  - `setSize` clamps a height above `MAX` down to `MAX` and a height below `MIN` up to `MIN`; non-finite (`NaN`/`Infinity`) input is rejected/ignored (maps to R3 resize + R5 clamp).
  - `reorder` persists the new order to `localStorage['rtb.workspace.v1']` and reload picks it up (maps to R2, scenario "reorder persists across reload").
  - `setSize` persists to `localStorage` and reload picks it up (maps to R3, scenario "resize persists across reload").
  - `reset()` clears `localStorage['rtb.workspace.v1']` (or resets it to defaults) and restores `order`/`sizes` to registry defaults (maps to R6).
  - `reorderArray` pure helper: moving an element preserves all others and produces the expected new order (unit test on the reducer itself, no store).
- [x] 1.6 Add a test in `frontend/src/stores/uiStore.test.ts` (or the closest existing test file for `uiStore`, create if none exists) verifying: `workspaceMode` defaults to `'fixed'`; `setWorkspaceMode('dockable')` persists to `localStorage['rtb.dashboard.workspaceMode.v1']`; a fresh store instance reading that key restores `'dockable'` (maps to R1, scenario "mode toggle persists").
- [x] 1.7 Run `cd frontend && npm test` and confirm all new tests pass and no existing test regresses.
- [x] 1.8 Commit Slice 1: `feat(ui-dockable-layout): add workspace store + mode flag` (package.json, panelRegistry.ts, workspaceStore.ts, uiStore.ts, workspaceStore.test.ts, uiStore.test.ts additions).

## Slice 2 — UI (PanelShell + TradingPage dockable branch)

- [x] 2.1 Create `frontend/src/components/layout/PanelShell.tsx`: a wrapper component that takes `{ panelId: string, children: React.ReactNode }`, uses `useSortable({ id: panelId })` from `@dnd-kit/sortable`, applies the `transform`/`transition` CSS via `@dnd-kit/utilities`' `CSS.Transform.toString`, renders a drag-handle affordance (grip icon/area with `{...attributes} {...listeners}`), a resize handle (bottom edge, pointer-based) that on `pointerdown`+`pointermove` tracks height locally and on `pointerup` calls `workspaceStore.setSize(panelId, newHeight)` (per design: persist on pointerup only, never per pointermove), and reads its own height via a per-panelId selector `useWorkspaceStore(s => s.sizes[panelId]?.height)` so resizing one panel does not re-render siblings. Applies existing dark-theme tokens (`--color-panel`, `--color-border`, `--color-focus-ring`) for the shell chrome, Tailwind-inline convention preserved.
- [x] 2.2 In `frontend/src/pages/TradingPage.tsx`, add a conditional dockable render branch for Column 5 gated on `workspaceMode === 'dockable'` (read via `useUiStore(s => s.workspaceMode)`):
  - Wrap the existing `COLUMN5_TABLES.filter(t => visibleTables[t.id] && revealedIds.has(t.id))` result with `DndContext` + `SortableContext` (`@dnd-kit/core` / `@dnd-kit/sortable`), sorted according to `useWorkspaceStore(s => s.order)` (filtered down to only the currently visible+revealed panelIds, preserving stored relative order; unknown/hidden ids excluded from the render — maps to R7 scenario "hidden table stays out of reorder list").
  - Each visible panel renders as `<PanelShell panelId={t.panelId}><Col5TableCell t={t} /></PanelShell>` instead of the bare `<Col5TableCell key={t.id} t={t} />`.
  - `onDragEnd` handler computes the new order via the `reorderArray` helper and calls `workspaceStore.reorder(newOrder)`.
  - The `workspaceMode === 'fixed'` branch (default) MUST remain the exact current JSX (`COLUMN5_TABLES.filter(...).map(t => <Col5TableCell key={t.id} t={t} />)`) — no wrapping, no new elements, no prop changes — verified byte-for-byte against the pre-change render (maps to R1, scenario "fixed mode renders unchanged").
- [x] 2.3 Add a "Reset layout" control (button) visible only in `dockable` mode, near the existing `TableVisibilityPicker` in Column 5's header area, calling `useWorkspaceStore(s => s.reset)` on click (maps to R6).
- [x] 2.4 Confirm composability: verify (manually or via test) that toggling a Column 5 table's visibility via `TableVisibilityPicker` does not write to or read from `rtb.workspace.v1`, and that reordering/resizing in dockable mode does not write to or read from `rtb.column5.visibleTables.v2` (maps to R4 and R7).
- [x] 2.5 Add/extend `frontend/src/components/layout/PanelShell.test.tsx` (RTL): renders drag handle + resize handle elements when mounted standalone; assert DOM structure only (per design's testing note — jsdom lacks pointer/layout support for dnd-kit sensors, do not simulate real drag physics).
- [x] 2.6 Add a `TradingPage` test (new file or extend existing `TradingPage.test.tsx` if present) asserting: with `workspaceMode: 'fixed'` (default), Column 5 renders the same DOM structure/order as before this change (fixed-mode-unchanged guard, maps to R1); with `workspaceMode: 'dockable'`, calling the `reorderArray`-derived `onDragEnd` handler (invoked directly, not via simulated pointer drag) updates rendered order and persists via `workspaceStore`.
- [x] 2.7 Run `cd frontend && npm test` and confirm all tests pass (Slice 1 + Slice 2), including no regressions in the existing `CachePanel` suite and any other existing `TradingPage`-adjacent tests.
- [x] 2.8 Commit Slice 2: `feat(ui-dockable-layout): dockable column 5 UI` (PanelShell.tsx, TradingPage.tsx, PanelShell.test.tsx, TradingPage test additions).

---

## Acceptance Criteria

| # | Criterion | Spec ref |
|---|-----------|----------|
| AC1 | `workspaceMode` defaults to `'fixed'`; `TradingPage` Column 5 renders byte-identical JSX to pre-change when `fixed` | R1 |
| AC2 | Toggling `workspaceMode` to `'dockable'` persists across reload | R1 |
| AC3 | In `dockable` mode, dragging a Column 5 panel reorders it and the order persists across reload | R2 |
| AC4 | In `dockable` mode, resizing a Column 5 panel's height persists across reload | R3 |
| AC5 | Order/size persist under `rtb.workspace.v1`, isolated from `rtb.dashboard.colVisible.v1` and `rtb.column5.visibleTables.v2` | R4 |
| AC6 | Missing/corrupt/partial `rtb.workspace.v1` degrades gracefully to defaults, no thrown error | R5 |
| AC7 | Unknown panel IDs in storage are dropped; new registry panels appear with defaults; existing customizations are preserved | R5 |
| AC8 | "Reset layout" restores registry defaults and clears/resets `rtb.workspace.v1` | R6 |
| AC9 | No indicator table removed; hidden tables excluded from dockable reorder surface and restored correctly when re-shown | R7 |
| AC10 | `cd frontend && npm test` green (all new + existing tests) | Proposal success criteria |
| AC11 | No `backend/` or `backend_nautilus/` files touched | Proposal LEGACY vs CANÓNICO |

---

## Verification Commands

```bash
cd frontend
npm install
npm test
npm run test:watch   # optional, iterative dev
```

Manual smoke check:
1. `npm run dev`, load the trading page — confirm default (`fixed`) layout is visually identical to before this change.
2. Toggle `workspaceMode` to `dockable` (via whatever control/dev-flag is wired) — confirm drag handles/resize handles appear only in Column 5.
3. Drag-reorder two panels, reload — confirm order persists.
4. Resize a panel, reload — confirm height persists.
5. Hide a Column 5 table via the existing visibility picker while in dockable mode — confirm it drops out of the reorder surface; re-show it — confirm it reappears.
6. Click "Reset layout" — confirm order/size return to defaults.
7. Manually corrupt `localStorage['rtb.workspace.v1']` (set to `"{not json"`) and reload — confirm no crash, defaults render.

---

## Notes

- **Stage 2 (cross-column docking of columns 1–4) is explicitly out of scope** — do not extend `PANEL_REGISTRY`/`PanelShell` usage beyond Column 5 in this change.
- **No backend/backend_nautilus changes** — this is a pure frontend/presentation-layer change; zero fidelity impact.
- **dnd-kit jsdom limitation**: do not attempt to simulate real pointer/drag physics in tests — validate reorder logic via the pure `reorderArray(order, from, to)` reducer and via direct handler invocation, per design's Testing Strategy.
- **Review budget guard**: if Slice 2's diff pushes the total past ~430 lines, defer `PanelShell.test.tsx` interaction assertions (task 2.5) to a follow-up commit on the same branch — Slice 1 store tests and the fixed-mode-unchanged guard (task 2.6, first assertion) are non-negotiable and must ship in the same PR as the UI change they protect.
