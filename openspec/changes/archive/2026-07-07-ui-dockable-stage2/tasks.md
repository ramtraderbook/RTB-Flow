# Tasks: Complete Cross-Column Dockable Layout (UI Fase 2.1 — Stage 2)

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | ~770 (registry ~120, store+migration+tests ~220, PanelShell ~80, TradingPage dockable render ~200, parity/render tests ~150) |
| 400-line budget risk | High |
| Chained PRs recommended | No — user wants ONE feature branch on this worktree, not stacked PRs |
| Suggested split | Single PR / single branch, 5 commit-sized slices (one commit per slice below) |
| Delivery strategy | single-pr (one worktree branch, user merges manually) |
| Chain strategy | not applicable — sequential commits, not sequential PRs |

Decision needed before apply: Yes (confirm single-branch/5-commit delivery before starting Slice 1)
Chained PRs recommended: No
400-line budget risk: High
Post-apply recommendation: run `judgment-day` given the load-bearing fixed-mode path (per design Open Questions).

---

## Suggested Work Units (commit-sized slices, ONE branch)

| Slice | Goal | Commit | Notes |
|-------|------|--------|-------|
| 1 | All-panel registry | `feat(ui-dockable-stage2): extend panelRegistry to all columns 1-5` | Pure data/type change, no render change yet |
| 2 | Placement store + v1→v2 migration | `feat(ui-dockable-stage2): placement store with v1->v2 migration` | Pure store change; TradingPage still untouched |
| 3 | Cross-column DnD render | `feat(ui-dockable-stage2): cross-column dnd-kit render in dockable mode` | Fixed mode JSX must remain byte-identical |
| 4 | Behavior preservation | `feat(ui-dockable-stage2): preserve deep-link/focus/hotkeys under cross-column docking` | Regression-guard slice |
| 5 | Sizing semantics + reset UI + polish | `feat(ui-dockable-stage2): sizing semantics, reset layout, empty-column polish` | Final slice, closes acceptance criteria |

---

## Slice 1: All-panel registry (`frontend/src/config/panelRegistry.ts`)

Spec: R9 (All Panels Preserved and Reachable by Default)

- [x] 1.1 Define `SizingKind = 'grow' | 'fixed'` type and `PanelDef` interface (`panelId`, `label`, `group`, `Component`, `props?`, `defaultColumn: 1|2|3|4|5`, `defaultOrder: number`, `sizing: SizingKind`, `minHeight?: number`, `shell?: string`) in `panelRegistry.ts`.
- [x] 1.2 Add registry entries for Column 1: `panel-aggressive` (AggressiveOrders, threshold 0.01, `sizing: 'grow'`), `panel-whales` (AggressiveOrders, threshold 1.0, `sizing: 'grow'`), Whale Percentiles (`sizing: 'fixed'`) — each with a stable `panelId`, `defaultColumn: 1`, and sequential `defaultOrder` matching today's visual order.
- [x] 1.3 Add registry entries for Column 2: DOM Table (`sizing: 'grow'`), OB Depth Table (`sizing: 'fixed'`) — `defaultColumn: 2`.
- [x] 1.4 Add registry entries for Column 3: Footprint Live Table (`sizing: 'grow'`), DOM Panel (`sizing: 'grow'`) — `defaultColumn: 3`.
- [x] 1.5 Add registry entries for Column 4: Signals History Panel (`sizing: 'grow'`), Volume Analysis Table (`sizing: 'fixed'`), Trade Activity Table (`sizing: 'fixed'`) — `defaultColumn: 4`.
- [x] 1.6 Verify Column 5's existing Stage-1 entries are preserved as-is (same `panelId`s, `defaultColumn: 5`, `shell` container-query classes untouched) — no behavior change for Column 5.
- [x] 1.7 Add `minHeight` where the design calls it out (DOM/footprint panels `minHeight: 280`); leave `undefined` elsewhere (falls back to `DEFAULT_DOCK ≈ 360` at render time in Slice 5).
- [x] 1.8 Add/extend `panelRegistry.test.ts`: assert every panel from columns 1-5 has a unique `panelId`, a valid `defaultColumn` (1-5), a non-negative `defaultOrder`, and a `sizing` of `'grow'` or `'fixed'`; assert no duplicate `panelId`s across the whole registry; assert Column 1's two `AggressiveOrders` entries have distinct `panelId`s and distinct `props.threshold`.
- [x] 1.9 Run `cd frontend && npm test -- panelRegistry` — confirm green before moving to Slice 2.
- [x] 1.10 Commit Slice 1: `feat(ui-dockable-stage2): extend panelRegistry to all columns 1-5`.

## Slice 2: Placement store + v1→v2 migration (`frontend/src/stores/workspaceStore.ts`)

Spec: R4 (Dedicated Placement Persistence Key), R5 (Graceful Degradation on Corrupt/Partial State), R6 (Reset Control)

- [x] 2.1 Define `WorkspaceV2` interface: `{ version: 2, placement: Record<string, { column: number; order: number; size?: { height?: number } }> }`.
- [x] 2.2 Implement `loadPlacement()`: read `rtb.workspace.v2`, `try/catch` JSON parse; on any parse/shape error, return registry defaults (never throw).
- [x] 2.3 Implement defensive merge against `PANEL_REGISTRY`: drop any `panelId` in storage not present in the registry; any registry panel absent from storage falls back to its `defaultColumn`/`defaultOrder`; clamp/drop non-finite `size.height`; re-normalize each column's `order` values to a contiguous `0..n` sequence.
- [x] 2.4 Implement `migrateV1ToV2()`: when no `rtb.workspace.v2` key exists but a Stage-1 `rtb.workspace.v1` (col5 order-only) key does, map v1 Column 5 relative order into `placement[panelId].order` for col5 panels, map v1 `sizes` into `placement[panelId].size`, and assign every other registered panel (columns 1-4) its registry default column/order — write the result as v2, leave v1 untouched.
- [x] 2.5 Implement pure reducer `movePanel(placement, panelId, targetColumn, targetIndex)`: returns new placement with `panelId` reassigned to `targetColumn` at `targetIndex`, source and target columns' `order` re-normalized; no store/React dependency (unit-testable in isolation, mirrors `reorderVisibleWithinFull`).
- [x] 2.6 Implement pure reducer `reorderInColumn(placement, column, fromIndex, toIndex)`: returns new placement with that column's panels reordered, `order` re-normalized; other columns untouched.
- [x] 2.7 Implement pure reducer `setSize(placement, panelId, height)`: returns new placement with `placement[panelId].size.height` set/clamped to `[MIN,MAX]`; no-op (or drop) for panels whose `sizing` is `'fixed'`.
- [x] 2.8 Implement `reset()`: clears the `rtb.workspace.v2` localStorage key and restores placement to registry defaults for every panel across all 5 columns.
- [x] 2.9 Wire `loadPlacement`/`migrateV1ToV2`/reducers into `workspaceStore.ts`'s Zustand store (persist-on-write to `rtb.workspace.v2`), keeping `colVisible` and `column5.visibleTables.v2` state untouched and independent.
- [x] 2.10 Add tests to `workspaceStore.test.ts`: `movePanel` cross-column reassigns + re-normalizes both source/target columns; `reorderInColumn` reorders within one column only; `setSize` clamps to bounds and no-ops for `'fixed'` sizing; `reset()` restores all-column registry defaults and clears the v2 key.
- [x] 2.11 Add migration tests: v1-only state (col5 order-only) migrates cleanly to v2 with cols 1-4 at registry defaults; v2-present state ignores v1 entirely.
- [x] 2.12 Add corrupt/partial-state tests: invalid JSON → registry defaults, no throw; partial v2 (some panels missing) → missing panels fall back to registry default; unknown `panelId` in storage → dropped; out-of-range/missing `column` value on a known panel → falls back to that panel's registry default column.
- [x] 2.13 Add isolation test: mutating placement (move/reorder/resize) does not alter `colVisible` state, and vice versa.
- [x] 2.14 Run `cd frontend && npm test -- workspaceStore` — confirm all reducer/migration/corrupt-state tests green.
- [x] 2.15 Commit Slice 2: `feat(ui-dockable-stage2): placement store with v1->v2 migration`.

## Slice 3: Cross-column DnD render (`frontend/src/pages/TradingPage.tsx`, `frontend/src/components/layout/PanelShell.tsx`)

Spec: R2 (Panel Reorder Any Column), R8 (Cross-Column Move), R11 (Empty Column Remains Valid and Droppable), R10 (Fixed Mode Remains Byte-Identical — CRITICAL guard)

- [x] 3.1 **Guard first**: before any edit, snapshot the current fixed-mode JSX branch in `TradingPage.tsx` (the hardcoded columns 1-4 stack + Stage-1 col5 branch) — this branch must not be touched by this slice or any later slice.
- [x] 3.2 Add a `columnPanels(placement, colVisible, columnNumber)` selector that returns the sorted, visibility-filtered list of `panelId`s for one column, sourced from `PANEL_REGISTRY` + placement.
- [x] 3.3 Implement the dockable-mode render: 5 `<DndContext>`-wrapped droppable columns (dnd-kit multiple-containers), each column a `SortableContext` over its `columnPanels()` result, each panel rendered inside the existing `PanelShell` component (reused, not duplicated).
- [x] 3.4 Ensure each empty column still renders as a valid droppable target (a droppable with zero sortable children, not conditionally unmounted) — satisfies R11.
- [x] 3.5 Implement `onDragOver`: when the dragged panel's container (column) changes, compute the new source/target column + insertion index and call `movePanel` (live re-render during drag, no persistence yet).
- [x] 3.6 Implement `onDragEnd`: finalize the placement (call `movePanel`/`reorderInColumn` as needed) and persist via the store's write path (`rtb.workspace.v2`).
- [x] 3.7 Keep `data-col`, `id="panel-*"`, and per-panel `ErrorBoundary` wrapping identical between fixed and dockable renders (same contract, both modes) so downstream deep-link/focus/error-isolation logic does not need to branch.
- [x] 3.8 Verify (read-only diff review) that the fixed-mode JSX branch identified in 3.1 has zero line changes.
- [x] 3.9 Add/extend `TradingPage.test.tsx`: dockable mode with no persisted placement renders every panel in its registry default column/order (matches fixed-mode order) — covers R9's scenario "default dockable layout matches current fixed layout".
- [x] 3.10 Add test: empty column (after simulating a `movePanel` call in test placement state) renders without throwing and remains a valid render target.
- [x] 3.11 Run `cd frontend && npm test -- TradingPage` — confirm green.
- [x] 3.12 Commit Slice 3: `feat(ui-dockable-stage2): cross-column dnd-kit render in dockable mode`.

## Slice 4: Behavior preservation (`frontend/src/pages/TradingPage.tsx`)

Spec: R12 (Preserved Behaviors Under Cross-Column Docking), R10 (Fixed Mode Remains Byte-Identical — CRITICAL guard, re-verified)

- [x] 4.1 Update `columnForPanel(panelId)` to be mode-aware: in `dockable` mode, derive from `placement[panelId].column`; in `fixed` mode, derive from the existing static `PANEL_TO_COLUMN` map — no shared code path that could leak placement into fixed mode.
- [x] 4.2 Verify deep-link hash-scroll (`window.location.hash` → scroll-to `id="panel-*"`) reads the panel's current DOM position regardless of which column placement put it in; no changes needed to the scroll logic itself if `id="panel-*"` contract holds, but add an explicit test.
- [x] 4.3 Verify focus mode + hotkeys (1-5, `f`, Space, `?`, Esc) continue to operate per-column (not per-panel), independent of which panels a column currently contains — no column-count-dependent logic should assume static content.
- [x] 4.4 Verify `colVisible` composes correctly: hidden tables are excluded from `columnPanels()` output (not rendered in the docking surface), and re-enabling visibility restores them at their last known or default column/position (per R7 scenario).
- [x] 4.5 Verify container queries / responsive `COLUMN_TRACKS` classes are applied identically regardless of dockable vs fixed mode or panel placement.
- [x] 4.6 Add test: deep-link to a panel that has been moved (via test placement state) into a different column still scrolls to/highlights it correctly.
- [x] 4.7 Add test: fixed-mode parity — render `TradingPage` in fixed mode with a corrupt/legacy `rtb.workspace.v2`/v1 value present in localStorage; assert the render output (structure, panel order, columns) is identical to fixed-mode render with no localStorage value at all, and assert no placement read/write occurs for the fixed path (R10 scenario).
- [x] 4.8 Add test: one panel's simulated render error is contained by its `ErrorBoundary` and siblings in the same column (and other columns) continue to render, after a cross-column move.
- [x] 4.9 Run `cd frontend && npm test -- TradingPage` — confirm all behavior-preservation and fixed-parity tests green.
- [x] 4.10 Commit Slice 4: `feat(ui-dockable-stage2): preserve deep-link/focus/hotkeys under cross-column docking`.

## Slice 5: Sizing semantics + reset UI + polish (`frontend/src/components/layout/PanelShell.tsx`, `frontend/src/pages/TradingPage.tsx`)

Spec: R3 (Panel Resize Any Panel), R6 (Reset Control), R7 (No Data Loss, Composability with Visibility), R11 (Empty Column, final polish)

- [x] 5.1 Update `PanelShell` to be `sizing`-aware: render the resize handle only when the panel's `sizing` is `'grow'`; `'fixed'`-sizing panels render at natural/intrinsic height with no resize affordance.
- [x] 5.2 Implement docked-height default for `'grow'` panels: `minHeight ?? DEFAULT_DOCK (≈360)`, with DOM/footprint panels honoring their registry `minHeight: 280`; height overridable by `placement[panelId].size.height` when present.
- [x] 5.3 Wire resize-handle drag → `setSize` reducer call on pointer-up (not on every pointermove) to match the "persist once" performance requirement from the design.
- [x] 5.4 Confirm fixed mode keeps today's exact `flex` values (no `sizing`/`PanelShell` height override logic executes in the fixed branch).
- [x] 5.5 Add a "Reset layout" control (button) in dockable mode wired to the store's `reset()`; confirm it restores every panel to its registry default column/order/size and clears/reinitializes the `rtb.workspace.v2` key.
- [x] 5.6 Confirm empty-column handling end-to-end: dragging the last panel out of a column leaves that column rendering as an empty, still-droppable target (no error), and the state persists across reload (R11 full scenario, first tested at the reducer level in Slice 2/3; here verify the full UI path).
- [x] 5.7 Add test: resizing a `'grow'` panel persists the new height across a simulated reload (store round-trip); resizing is a no-op / hidden affordance for a `'fixed'`-sizing panel.
- [x] 5.8 Add test: "Reset layout" button click restores registry defaults for panels previously moved/reordered/resized in the test setup.
- [x] 5.9 Add test: dragging the only panel out of column 1 leaves column 1 empty and droppable; dragging a panel back into the now-empty column 1 succeeds and persists.
- [x] 5.10 Run `cd frontend && npm test` (full suite) — confirm entire suite green, including Slices 1-4 tests, with no regressions.
- [x] 5.11 Manual smoke check: `cd frontend && npm run dev`, toggle `workspaceMode` to `dockable`, drag a panel between columns, resize a `'grow'` panel, click "Reset layout", verify no console errors.
- [x] 5.12 Commit Slice 5: `feat(ui-dockable-stage2): sizing semantics, reset layout, empty-column polish`.

---

## Critical Task — Fixed-Mode Byte-Identity Guard

- [x] G.1 Add an explicit regression test (part of Slice 3/4 test additions, tracked here for visibility) asserting that the fixed-mode JSX render path is never edited by this change: snapshot-test (or structural assertion) `TradingPage` in `fixed` mode BEFORE Slice 1 and again AFTER Slice 5, and assert identical rendered DOM structure (same columns, same panel order, same element structure) for the same input props/state.
- [x] G.2 Add a source-level guard note (code comment or lint-ignore boundary, not enforced by CI) at the top of the fixed-mode branch in `TradingPage.tsx`: `// STAGE 2 GUARD: this branch must remain byte-identical — registry/placement changes feed ONLY the dockable branch below.`
- [x] G.3 During PR self-review (before final commit), diff the fixed-mode branch against its pre-Slice-1 state and confirm zero line changes; if any diff exists, treat it as a blocking regression before merging.

---

## Acceptance Criteria

| # | Criterion |
|---|-----------|
| AC1 | `PANEL_REGISTRY` describes every panel across columns 1-5 with `panelId`, `defaultColumn`, `defaultOrder`, `sizing`, and optional `props`/`minHeight` |
| AC2 | `workspaceStore` persists placement to `rtb.workspace.v2`; v1 (`rtb.workspace.v1`) is left untouched and migrates cleanly when v2 is absent |
| AC3 | Corrupt/partial/unknown-id/out-of-range placement never throws; falls back to registry defaults per-panel |
| AC4 | In dockable mode, any panel can move across any of the 5 columns, reorder within a column, and resize (when `sizing: 'grow'`); all three persist across reload |
| AC5 | Fixed mode renders byte-identical output regardless of persisted placement state (v1, v2, corrupt, or absent) — verified by G.1 |
| AC6 | Deep-link hash-scroll, focus mode + hotkeys, `colVisible` presets, and per-panel `ErrorBoundary` isolation all continue to work after cross-column moves |
| AC7 | Empty columns render without error and accept panels dragged back in |
| AC8 | "Reset layout" restores registry defaults for all panels across all 5 columns and clears/reinitializes `rtb.workspace.v2` |
| AC9 | `cd frontend && npm test` green (full suite, no regressions) |
| AC10 | No indicator table removed; zero `backend/` or `backend_nautilus/` changes |

---

## Verification Commands

```bash
# Frontend tests (Vitest + Testing Library)
cd frontend && npm test

# Targeted test runs during development
cd frontend && npm test -- panelRegistry
cd frontend && npm test -- workspaceStore
cd frontend && npm test -- TradingPage

# Manual smoke check
cd frontend && npm run dev
# Navigate to the trading page, toggle workspaceMode to 'dockable',
# drag a panel between columns, resize a grow panel, click "Reset layout"
```

---

## Notes

- **Single branch, 5 commits — NOT chained PRs.** All 5 slices land on this one worktree branch (`ui-dockable-stage2`); the user merges manually. Do not open separate PRs per slice.
- **Fixed mode is the hard guardrail.** Slices 3 and 4 must not touch the existing fixed-mode JSX branch in `TradingPage.tsx`. The Critical Task section (G.1-G.3) exists specifically to catch any accidental edit before merge.
- **Never build after changes** (per project convention) — rely on `npm test` + manual dev-server smoke check only.
- **Review budget guard:** if total changed lines exceed ~770 materially during implementation, do not split into multiple PRs (user preference); instead re-scope Slice 5 polish items (5.6, 5.9, 5.11) as an explicit follow-up commit still on this same branch, called out clearly in the final commit message.
- Post-Slice-5, run `judgment-day` (fresh adversarial review) given the load-bearing fixed-mode path, per the design's Open Questions recommendation.
