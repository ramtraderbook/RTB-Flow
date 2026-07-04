# Apply Progress - ui-dockable-layout

This file did not exist prior to the judgment-day fix pass; created now to
record the fixes applied in response to `verify-report.md` (PASS WITH
WARNINGS) plus one additional blind-judge review round.

## Judgment-day fixes

Synthesized from two blind judges (converged), applied surgically against
`feat/ui-dockable-layout`. Each fix below required and got a new Vitest test
(fails before / passes after).

- **F1 (CRITICAL, fixed)** — Reset layout did not reset a panel resized this
  session. `PanelShell.tsx`'s local `liveHeight` state was set on resize and
  never cleared, so `height = liveHeight ?? savedHeight` kept preferring the
  stale local value even after `reset()` cleared the store. Fixed: resize now
  tracks `lastHeight` in `dragStateRef`, commits it via `setSize` on
  `pointerup`, then clears `liveHeight` to `null` so render falls back to the
  store. Test: `PanelShell.test.tsx` — "falls back to the default height
  after reset(), even for a panel resized this session (F1)".

- **F2 (BLOCKING, fixed)** — No UI entry point to enable dockable mode
  (`setWorkspaceMode`/`toggleWorkspaceMode` were unused). Fixed: added
  `WorkspaceModeToggleButton` in `TradingPage.tsx`, rendered in the Column 5
  header controls in BOTH fixed and dockable mode (fixed mode needs it too —
  it's the only way to reach dockable mode at all). Spanish label `Modo dock`
  / `Modo fijo` reflecting current state, with Spanish `title`/`aria-label`.
  Test: `TradingPage.test.tsx` — "F2: a mode toggle button flips
  workspaceMode fixed <-> dockable".

- **F3 (fixed)** — `workspaceStore.load()` allowed duplicate ids in the
  restored `order` (e.g. hand-edited/corrupt `localStorage`), which would
  produce duplicate React keys and a broken `SortableContext`. Fixed:
  dedupe via `[...new Set(filtered)]` after the known-id filter, before
  appending any missing registry ids. Test: `workspaceStore.test.ts` —
  "dedupes a stored order containing a duplicated id (F3)".

- **F4 (fixed)** — Resize handle had no `pointercancel` handling and no
  `touch-action` guard; a stray `pointermove` after a cancelled/lost drag
  could silently resize the panel. Fixed: added `onPointerCancel` (clears
  `dragStateRef`/`liveHeight` WITHOUT persisting), guarded
  `onResizePointerMove` to require both an active `dragStateRef` AND
  `e.buttons === 1`, and set `touchAction: 'none'` on the resize handle.
  Test: `PanelShell.test.tsx` — "ignores pointermove without an active drag /
  without the primary button held (F4)".

- **F5 (fixed)** — `handleCol5DragEnd` computed reorder indices against the
  full persisted `workspaceOrder`, but the drag surface (`SortableContext`)
  only renders the VISIBLE subsequence (`dockableCol5Panels`). A hidden panel
  sitting between two visible ones would get displaced by the splice even
  though the user never dragged it — violating the design's promise that a
  hidden panel "restores its last known position". Fixed: reorder is now
  computed against the visible subsequence, then spliced back into the full
  `workspaceOrder` in place (hidden ids keep their absolute slot). Note this
  supersedes `verify-report.md` WARNING #3, which had assumed the
  full-order-index behavior was intentional — it was not; it was the actual
  bug this fix closes. Test: `TradingPage.test.tsx` — "F5: dragging a
  visible panel past another does not displace a hidden panel between them".

- **F6 (fixed)** — English UI copy inconsistent with the Spanish dashboard.
  "Reset layout" -> "Restablecer diseño"; `PanelShell` drag/resize handle
  `aria-label`s translated to Spanish (`Arrastrar para reordenar {panelId}`,
  `Redimensionar panel {panelId}`) with matching Spanish `title` tooltips.
  Code identifiers/comments remain English per convention.

- **F7 (fixed, cosmetic)** — Nested double horizontal scrollbar in dockable
  mode: `PanelShell`'s content wrapper set `overflow: 'auto'` (both axes)
  while the wrapped `Col5TableCell`'s own `.indicator-panel-shell` class
  already owns `overflow-x: auto`. Fixed: `PanelShell`'s content wrapper now
  only owns `overflowY: 'auto'` (`overflowX: 'hidden'`), leaving horizontal
  overflow solely to the inner shell class. Fixed mode is untouched (`PanelShell`
  only mounts in dockable mode). No dedicated test added — purely a CSS
  overflow-ownership change with no new behavior to assert; covered
  indirectly by existing `PanelShell` render tests still passing.

- **F8 (fixed, low-risk)** — Added `PointerSensor` + `KeyboardSensor` (with
  `sortableKeyboardCoordinates`) to the Column 5 `DndContext` via
  `useSensors`, so the focusable drag handle button supports keyboard
  reorder (Tab + arrow keys/space), not just pointer drag. No new dedicated
  test — dnd-kit's keyboard sensor interaction is not reliably simulatable in
  jsdom (same constraint noted in `PanelShell.test.tsx` for pointer drag);
  the existing regression + reorder tests confirm the sensor wiring did not
  break anything.

## Test results after fixes

```
npm test
 Test Files  36 passed (36)
      Tests  284 passed (284)
```

Baseline before this pass: 36 files / 279 tests (per `verify-report.md`).
Net: +5 tests (F1 x1, F3 x1, F4 x1, F2 x1, F5 x1), 0 new files, 0 regressions.

## Files changed

- `frontend/src/components/layout/PanelShell.tsx` (F1, F4, F6, F7)
- `frontend/src/components/layout/PanelShell.test.tsx` (F1, F4 tests)
- `frontend/src/stores/workspaceStore.ts` (F3)
- `frontend/src/stores/workspaceStore.test.ts` (F3 test)
- `frontend/src/pages/TradingPage.tsx` (F2, F5, F6, F8)

## Final polish (re-judge P1/P2)

Applied after a second re-judge pass on top of the fixes above.

- **P1 (MEDIUM, fixed)** — `handleCol5DragEnd` in `TradingPage.tsx` computed
  the visible-subsequence reorder inline, and `TradingPage.test.tsx` re-implemented
  the same splice inline to test a COPY of the logic — a regression in the
  real handler would not have been caught. Fixed: extracted the logic into an
  exported pure function `reorderVisibleWithinFull(fullOrder, visibleIds,
  activeId, overId)` next to `reorderArray` in `workspaceStore.ts`.
  `handleCol5DragEnd` is now a thin adapter that guards `!over` and delegates
  to the pure function. Added direct unit tests in `workspaceStore.test.ts`:
  visible-subsequence reorder with a hidden panel keeping its slot, adjacent
  swap with no hidden panel, `activeId === overId` no-op, unknown id
  no-op/unchanged, and a set-equality assertion that no id is ever dropped or
  duplicated.

- **P2 (LOW, fixed)** — `PanelShell.tsx`'s `onResizePointerUp` always called
  `setSize(panelId, drag.lastHeight)`, even for a plain click with no
  movement (persisting a size the user never asked to change). Fixed: guard
  the `setSize` call with `drag.lastHeight !== drag.startHeight`; `liveHeight`
  is still cleared to `null` unconditionally. Added
  `PanelShell.test.tsx` tests: pointerdown -> pointerup with no move does not
  persist a size, and a real move still persists.

### Test results after final polish

```
npm test
 Test Files  36 passed (36)
      Tests  291 passed (291)
```

Baseline before this pass: 36 files / 284 tests. Net: +7 tests (P1 x5,
P2 x2), 0 new files, 0 regressions. FIXED-mode regression guard
(`TradingPage.test.tsx` — "fixed mode (default): renders col5 panels in
registry order...") still passes unchanged.

### Files changed (final polish)

- `frontend/src/stores/workspaceStore.ts` — added exported
  `reorderVisibleWithinFull` pure function
- `frontend/src/stores/workspaceStore.test.ts` — added direct unit tests for
  `reorderVisibleWithinFull`
- `frontend/src/pages/TradingPage.tsx` — `handleCol5DragEnd` now delegates to
  `reorderVisibleWithinFull` instead of inlining the splice
- `frontend/src/components/layout/PanelShell.tsx` — guard `setSize` in
  `onResizePointerUp` on actual movement
- `frontend/src/components/layout/PanelShell.test.tsx` — added no-move /
  real-move tests for the resize-persist guard
- `frontend/src/pages/TradingPage.test.tsx` (F2, F5 tests)
