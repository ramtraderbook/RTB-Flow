# UI Dockable — Judgment-Day Round 1 Fixes

Surgical fixes on the already-shipped Complete Dockable Trading Layout (UI
Fase 2.1 / `ui-dockable-stage2`). Applied directly on branch
`feat/ui-dockable-fixes` (worktree `.worktrees/ui-dockable-fixes`), NOT as a
new SDD change.

Gates: `npm run typecheck` → 0 errors. `npm test` → 492/492 green.

## Group 1 — drag activation threshold + cancel drop outside grid

- **I1 (fixed)**: `dockSensors`'s `PointerSensor` now has
  `activationConstraint: { distance: 6 }` (`TradingPage.tsx`). A click with
  sub-6px jitter no longer arms a drag.
- **I2 (fixed)**: `collisionDetectionStrategy` no longer unconditionally falls
  back to `closestCorners` (which always resolves to something). Before that
  fallback, it checks whether the drag pointer is still inside the grid
  container's own bounding box (`gridRef`, attached to `.responsive-grid`).
  If the pointer is outside the grid entirely, it returns `[]` (no
  collision), so `over` resolves to `null` and `handleDragEnd`'s existing
  `overId === null` branch no-ops the drop. The bounds check itself is
  extracted as a pure, exported helper (`isPointerOutsideRect`) so it's
  directly unit-testable without simulating a real dnd-kit pointer drag
  (jsdom has no reliable pointer sensor). `handleDragEnd`'s early-return on a
  missing `over` was already present and needed no change.

## Group 2 — global-header mode toggle + scrollable dockable columns

- **I3 (fixed)**: extracted `WorkspaceModeToggleButton` and a new
  `WorkspaceResetButton` (dockable-mode-only, self-gating) into
  `frontend/src/components/WorkspaceControls.tsx`, and render both in the
  ALWAYS-VISIBLE `Header.tsx`, next to `LayoutPresetSelector`. This is
  ADDITIVE — the existing column-5 toggle (fixed mode: `:824`) and the
  dockable extraTop toggle+reset (`:871-878` pre-fix) are left in place. The
  bug was that the ONLY toggle lived inside column 5, which the default
  `scalping` preset hides on screens narrower than ~2360px — the feature was
  invisible by default. Duplicating the controls into the header (rather
  than moving them) avoids touching two already-passing tests
  (`TradingPage.test.tsx`'s F2 mode-toggle test and the reset-layout test),
  which assert against TradingPage's own render tree, independent of Header.
- **I4 (fixed)**: `DockableColumn`'s columns 1-4 now use `overflowY: 'auto'`
  instead of `overflow: 'hidden'` (column 5 already scrolled). Stacking
  several panels in a dockable column now scrolls instead of clipping the
  lower panels and their drag/resize handles. Fixed-mode columns are
  untouched.

## Group 3 — fixed-mode deep-link, hotkey/drag clash, real drag-handler test

- **M1 (fixed)**: added `id="panel-whales"` and `id="panel-whale-pct"` to the
  two fixed-mode column-1 sub-divs (`WHALES ≥ 1 BTC` and `WhalePercentiles`),
  and added `'panel-whales': 1, 'panel-whale-pct': 1` to `PANEL_TO_COLUMN`.
  `/#panel-whales` and `/#panel-whale-pct` deep-links now resolve in fixed
  mode (dockable mode already worked, since the registry already declared
  both panelIds).
  - **Test fallout (expected, updated)**: `TradingPage.test.tsx`'s
    byte-identity assertions (R10) enumerate every rendered `panel-*` id in
    DOM order — adding the two new ids is a deliberate, required part of
    this fix, so the three affected expectations were updated to include
    `'panel-whales', 'panel-whale-pct'` after `'panel-aggressive'`. The
    "structural parity" test (renders identically with/without persisted
    state) needed no change — it compares two renders of the SAME code, not
    a fixed list.
- **M2 (fixed)**: `useHotkeys` now bails out early when the keyboard event's
  target is (or is inside) a `[data-drag-handle]` element — the marker
  attribute was already present on `PanelShell`'s drag-handle button
  (`data-drag-handle={panelId}`), so only the hook needed the guard. Fixes
  Space (and other single-key hotkeys) firing the GLOBAL binding (e.g. tape
  pause) at the same time dnd-kit's keyboard sensor drives its own
  Space/arrow-key drag.
  - **Gotcha caught during verification**: the first pass used
    `t.closest(...)` unconditionally. Some `keydown` events (notably ones
    dispatched directly on `window`, as several existing tests do) have
    `e.target === window`, which has no `.closest` method — this threw
    `TypeError: t.closest is not a function` and silently broke an unrelated
    existing test (`focus mode still targets a column by data-col after
    panels have moved`, which dispatches on `window`). Fixed by guarding with
    `typeof t.closest === 'function'` before calling it.
  - Added a direct unit test (`useHotkeys.test.jsx`) asserting the hotkey
    does NOT fire when the target is a `[data-drag-handle]` element or one of
    its descendants.
- **C1 (fixed)**: extracted the CORE decision logic of `handleDragEnd` into
  an exported, framework-free pure function, `resolveDragEndAction`
  (`workspaceStore.ts`, next to the other pure reducers). It wraps the
  existing `resolveDragMove` and returns one of `null` (no-op — including
  `overId === null`, i.e. the I2 out-of-bounds cancel path), `{ type:
  'reorder', column, fromIndex, toIndex }`, or `{ type: 'move', panelId,
  column, index }`. `TradingPage.tsx`'s `handleDragEnd` is now a thin
  adapter: read the event, call the resolver, dispatch the ONE matching
  store action. Added direct Vitest unit tests covering: same-column sibling
  reorder, drop on `col-N` (both same-column "end of list" and cross-column
  "append"), cross-column move, self-drop no-op, `overId === null` no-op
  (the I2 out-of-bounds-cancel case), unresolvable `over` id, and unknown
  `active` panel. Also added direct unit tests for `isPointerOutsideRect`
  (inside/outside/on every axis/missing-pointer-or-rect for a keyboard
  drag) so the I2 collision-strategy branch has real coverage instead of
  relying on `closestCorners` never being exercised out-of-bounds in any
  existing test — this closes the coverage gap that let I1/I2 ship without
  a regression test in the first place.

## Group 4 — column-range guard, a11y labels, memo, docs, tests

- **T1 (fixed)**: `movePanel` (`workspaceStore.ts`) now rejects a
  non-integer or out-of-range (`<1` or `>5`) `targetColumn` as a no-op (new
  `isValidColumn` guard), instead of accepting it verbatim and silently
  placing a panel in a column that renders nowhere. `columnForPanel`
  (`TradingPage.tsx`) no longer blindly casts a raw placement `column`
  number to `ColumnId` — a new `isValidColumnId` type-guard validates first;
  anything invalid resolves to `null` (deep-link/focus code already treats
  `null` as "nothing to reveal/scroll to").
- **C2 (fixed)**: `PanelShell`'s drag/resize `aria-label`s now use the
  registry's human-readable `def.label` (e.g. "DOM") instead of the raw
  `panelId` (e.g. "panel-dom"), falling back to the raw id for an
  unregistered panel (matches the component's existing defensive fallbacks).
- **C3 (fixed)**: `TradingPage.tsx`'s column-5 `extraTop` (mode toggle +
  reset + table-visibility picker) is now wrapped in `useMemo` (deps:
  `resetWorkspace`, `visibleTables`, `setVisibleTables`) instead of being
  recreated as inline JSX on every render — this was defeating
  `DockableColumn`'s `memo` for column 5 specifically.
- **C4 (fixed)**: updated `workspaceStore.ts`'s header doc comment — it
  claimed `rtb.workspace.v1` is "left on disk untouched", which stopped being
  true once the B3 fix made `reset()` remove both `rtb.workspace.v2` AND
  `rtb.workspace.v1`. Comment now states v1 is untouched by every mutator
  EXCEPT `reset()`.
- **T4 (fixed)**: `DockableColumn`'s `useDroppable` for a hidden column
  (`colVisible[n] === false`) is now `disabled: !isVisible`, so a
  keyboard-driven dnd-kit move can no longer resolve `over` to an invisible
  column's droppable and drop a panel into it.
- **C6 (fixed)**: strengthened the fixed-mode parity test with prop-derived
  assertions — the two `AggressiveOrders` instances' distinct `title`
  ("ÓRDENES AGRESIVAS" vs "WHALES ≥ 1 BTC") and `defaultThreshold`-derived
  text (the whales panel's static "≥1 BTC", vs. the main panel's threshold
  SELECTOR buttons) are asserted, so a props swap between the two instances
  would now fail. Had to strip the nested `#panel-whales`/`#panel-whale-pct`
  subtree from the outer `#panel-aggressive` container's cloned text before
  the negative assertion, since `#panel-aggressive` is the OUTER column-1
  wrapper and structurally contains both nested sub-panels.
  - **Deferred nuance**: `storeKey` itself (which zustand array each
    instance reads) is not independently verified via seeded distinguishing
    store data — the test instead relies on `title`/`showSelector`-derived
    text differing between the two instances, which would catch a
    title/threshold/selector prop swap but not a `storeKey`-only swap in
    isolation. Flagged here rather than silently narrowing scope; a
    follow-up could seed `aggressiveOrders`/`whaleOrders` with
    distinguishable rows and assert each panel renders only its own.
- **C5 (fixed)**: added two migration/graceful-degradation tests to
  `workspaceStore.test.ts`: a non-integer `column` value (`1.5`) falls back
  to the registry default (same code path as T1's `isValidColumn`, exercised
  from the persisted-load side via `mergePlacement`), and two panels
  persisted with the SAME `order` in one column are re-normalized to a
  contiguous, collision-free sequence (both panels stay present).
- **T5 (dead-export cleanup, skipped)**: reviewed for genuinely dead exports
  after the above changes; none were found — `resolveDragMove` is still used
  directly by `resolveDragEndAction` and by its own existing test suite, and
  every other export remains referenced. No removals made.

## Summary

All 15 items (I1-I4, M1-M2, C1, T1, T4, C2-C6) implemented and verified.
Nothing deferred as incomplete — the one documented nuance (C6's `storeKey`
coverage gap) is a scoped, explicitly-flagged limitation, not a skipped
requirement.

## Round 2 polish

Both blind judges APPROVED round 1 and converged on ONE low-severity item.

Gates: `npm run typecheck` → 0 errors. `npm test` → 62 files / 496 tests green
(baseline 61/492 + 1 new test file / +4 tests).

- **P1 (fixed) — single source of truth for the workspace controls**: I3 was
  originally shipped ADDITIVE, not a relocation (see Group 2 above) — the
  header copies were rendered ALONGSIDE the pre-existing column-5-local
  `WorkspaceModeToggleButton` (fixed-mode header, and dockable `col5ExtraTop`)
  plus a col5-local "Restablecer diseño" button. Whenever column 5 was
  visible, this produced TWO buttons with the identical accessible name
  ("Cambiar a modo dock"/"Cambiar a modo fijo") — a duplicate-accessible-name
  a11y defect. Fix: removed both column-5-local copies from
  `TradingPage.tsx` — the fixed-mode header div that only wrapped
  `WorkspaceModeToggleButton` (was rendered right above `TableVisibilityPicker`
  in column 5) and the dockable `col5ExtraTop`'s toggle + reset button. The
  header (`Header.tsx` via `WorkspaceControls.tsx`) is now the ONLY render
  site for both controls — reachable in both fixed and dockable mode
  regardless of column 5's visibility. Column 5 keeps ONLY its own
  `TableVisibilityPicker` ("Tablas ⚙"), which is not redundant. Cleaned up now-
  dead code this left behind: the unused `resetWorkspace`/`toggleWorkspaceMode`
  local bindings and the `col5CtrlBtn` style const (no other callers).
  - **Test fallout (expected, updated — not deleted)**: `TradingPage.test.tsx`'s
    old F2 test ("a mode toggle button flips workspaceMode") and the R6 reset
    test both asserted against the now-removed column-5-local buttons.
    Updated honestly to reflect the new reality rather than deleted: F2 now
    asserts `TradingPage`'s own render contains NEITHER the toggle NOR the
    reset button, in BOTH fixed and dockable mode (a regression guard against
    the exact duplicate-button bug this fix closes); R6 still verifies the
    reducer-level guarantee (`useWorkspaceStore.reset()` restores registry
    defaults for a moved/resized panel) by calling the store action directly,
    since the button that used to trigger it no longer lives in
    `TradingPage`.
- **P2 (added) — missing header-control test coverage**: new
  `frontend/src/components/WorkspaceControls.test.tsx` (4 tests) covering the
  controls now that the header is their sole home: `WorkspaceModeToggleButton`
  flips `workspaceMode` fixed→dockable→fixed in the store; `WorkspaceResetButton`
  renders nothing while `workspaceMode === 'fixed'`; and renders + calls the
  workspace store's `reset()` (verified via a seeded `placement` size being
  cleared) while `workspaceMode === 'dockable'`. Also added the C2 aria-label
  regression assertion flagged in the round-2 review (drag/resize labels use
  the registry's human-readable label, e.g. "DOM", never the raw panelId,
  e.g. "panel-dom") to `TradingPage.test.tsx`'s existing dockable-mode
  drag/resize-handle test block, since C2 coverage was previously implicit
  (the fix existed in `PanelShell.tsx` but no test asserted the label text).
- Doc comments in `WorkspaceControls.tsx` updated to drop the stale
  "additive, not a relocation" framing and describe the header as the single
  source of truth post-polish.
- Nothing deferred.
