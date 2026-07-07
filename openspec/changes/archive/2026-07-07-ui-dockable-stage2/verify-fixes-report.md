# Verification Report -- ui-dockable-fixes (judgment-day round 1)

Change: ui-dockable-fixes (branch feat/ui-dockable-fixes, worktree .worktrees/ui-dockable-fixes)
Base: 861d84a (remote master) to HEAD (d56ef6d8)
Mode: doc-only verification (no formal spec/tasks/apply-progress artifacts exist for this change -- it was applied directly, not as a new SDD change; source of truth is openspec/changes/ui-dockable-stage2/jd-round1-fixes.md)
Verdict: PASS

## Gates (executed, not just claimed)

| Gate | Command | Result |
|---|---|---|
| Typecheck | npm run typecheck (tsc --noEmit) | 0 errors |
| Unit/component tests | npm test (vitest) | 492/492 passed, 61/61 test files, 0 failures |

Both match the doc's claimed gates exactly.

## Diff scope

9 files changed, 445 insertions(+), 67 deletions(-): Header.tsx, WorkspaceControls.tsx (new), PanelShell.tsx, useHotkeys.ts + .test.jsx (new), TradingPage.tsx + .test.tsx, workspaceStore.ts + .test.ts. All changes are additive or surgical; no component or indicator table was removed.

## Per-fix compliance matrix

| ID | Claim | Evidence | Status |
|---|---|---|---|
| I1 | PointerSensor gets activationConstraint distance 6 | TradingPage.tsx:486 useSensor(PointerSensor, { activationConstraint: { distance: 6 } }) | PASS |
| I2 | Out-of-bounds pointer causes no collision and cancels drop | TradingPage.tsx:634-645 collisionDetectionStrategy: after pointerWithin/rectIntersection fail, checks isPointerOutsideRect(pointer, grid.getBoundingClientRect()) and returns [] before falling back to closestCorners; handleDragEnd (:667-683) passes over ? String(over.id) : null into resolveDragEndAction, which returns null for overId === null (workspaceStore.ts:438+, tested). isPointerOutsideRect unit-tested directly (TradingPage.test.tsx:63-81, in/out on every axis + null/undefined). | PASS |
| I3 | Mode toggle + reset reachable from always-visible global header | WorkspaceControls.tsx exports WorkspaceModeToggleButton/WorkspaceResetButton; Header.tsx:8,282-283 renders both, additive next to LayoutPresetSelector. Column-5 toggle (fixed :894, dockable col5 useMemo block :602-615) verified still present -- not removed, purely additive. | PASS |
| I4 | Dockable columns 1-4 use overflowY auto | TradingPage.tsx:421-422, unconditional in DockableColumn (overflow: undefined, overflowY: 'auto') -- applies to all 5 dockable columns; fixed-mode column divs (:794-869) still use overflow: hidden, untouched. | PASS |
| M1 | Fixed-mode panel-whales/panel-whale-pct ids + PANEL_TO_COLUMN mapping | TradingPage.tsx:802,808 (id="panel-whales", id="panel-whale-pct"); PANEL_TO_COLUMN (:246-247) maps both to 1; columnForPanel (:276) reads the map. Byte-identity tests updated to include the 2 new ids in DOM order (TradingPage.test.tsx:88,97,104, :161). | PASS |
| M2 | useHotkeys bails when target is/inside [data-drag-handle] | useHotkeys.ts:55: if (t and typeof t.closest === 'function' and t.closest('[data-drag-handle]')) return. Guarded with typeof t.closest === 'function' (the documented gotcha for window-dispatched events). Direct test useHotkeys.test.jsx:59-77 covers handle element + descendant; regression for the e.target === window gotcha is exercised by the pre-existing press('a') (default target window) test still passing. | PASS |
| C1 | handleDragEnd core extracted as pure, tested resolveDragEndAction | workspaceStore.ts:438+; TradingPage.tsx's handleDragEnd (:667-683) is a thin adapter calling it and dispatching one action. Tests (workspaceStore.test.ts:485-536): same-column reorder, cross vs. same-column over===col-N, self-drop, overId===null, unresolvable over, unknown active. | PASS |
| T1 | movePanel/columnForPanel guard column to 1..5 | workspaceStore.ts:267-278 isValidColumn (integer, 1-5) gates movePanel; TradingPage.tsx:271-274 isValidColumnId gates columnForPanel, returning null on invalid. | PASS |
| T4 | Hidden column's useDroppable disabled | TradingPage.tsx:373 useDroppable({ id: 'col-N', disabled: !isVisible }). | PASS |
| C2 | ARIA labels use def.label, not raw id | PanelShell.tsx:70 const a11yLabel = def?.label ?? panelId; used at :171,204 in both drag/resize aria-labels. | PASS |
| C3 | extraTop memoized | TradingPage.tsx:602-615 useMemo(..., [resetWorkspace, visibleTables, setVisibleTables]), matches doc's stated deps exactly. | PASS |
| C4 | Reset doc comment corrected | workspaceStore.ts:8-14 states v1 is untouched "by every mutator EXCEPT reset()"; verified against actual reset() body (:516-524), which does remove both STORAGE_KEY_V2 and STORAGE_KEY_V1 -- comment now accurately describes code. | PASS |
| C5 | Migration edge-case tests added | workspaceStore.test.ts:232-240 (non-integer column 1.5 falls back to registry default) and :246-262 (duplicate order values re-normalized, both panels retained, distinct contiguous orders). Both assert real outcomes, not just "doesn't throw". | PASS |
| C6 | Fixed-parity test asserts props, not just id order | TradingPage.test.tsx:112-137: asserts title text ("ORDENES AGRESIVAS" vs "WHALES >= 1 BTC") and threshold-selector-derived text differ between the two AggressiveOrders instances, with the outer/nested DOM-nesting edge case (#panel-aggressive wraps #panel-whales) correctly handled via node cloning + subtree removal before the negative assertion. Doc's own flagged gap (storeKey not independently distinguished) is an honest, explicitly scoped limitation, not a silently narrowed test -- reviewed and accepted as-is. | PASS |

15/15 fixes verified against actual code + passing tests. 0 CRITICAL, 0 WARNING.

## Adversarial checks (regression-focused)

- Fixed-mode byte-identity tests (TradingPage.test.tsx "fixed mode byte-identity (R10)") still assert document.querySelector('[data-drag-handle]') / [data-resize-handle] are null -- fixed mode still has zero drag/resize affordances. The only change to these tests is the expected id list gaining panel-whales/panel-whale-pct, which is the deliberate, required consequence of M1, not a weakening.
- Column-5 mode toggle/reset in fixed mode (TradingPage.tsx:893-895) and in dockable mode (col5ExtraTop, :602-615) both still present -- I3's header duplication is confirmed additive, not a relocation, avoiding any risk to the two pre-existing TradingPage-scoped tests the doc calls out.
- No DomTable, FootprintLiveTable, AggressiveOrders, SignalsHistoryPanel, or other indicator table was removed -- all panel-* ids for columns 2-5 (panel-dom, panel-obdepth, panel-footprint-live, panel-passive-levels, panel-signals, panel-volume, panel-trades, panel-levels, panel-vwap, panel-vp, panel-delta) are unchanged in the fixed-mode render tree.
- useHotkeys's typeof t.closest === 'function' guard is real, not merely claimed -- confirmed in source; the pre-existing "focus mode still targets a column by data-col after panels have moved" test (which dispatches keydown on window, i.e. e.target === window) is part of the passing 492-test run, confirming the gotcha fix didn't regress that path.
- resolveDragEndAction/isPointerOutsideRect are genuinely pure and framework-free (no dnd-kit/DOM imports in their signatures), so their unit tests are real coverage of the I2/C1 logic, not shallow snapshot assertions.

## Gaps / notes (non-blocking)

- No sdd/{change-name}/spec, /tasks, or /apply-progress engram artifacts exist for ui-dockable-fixes -- this was executed as a direct branch fix, not a full SDD change cycle. Verification here is therefore against the JD fix-doc + actual code/tests (graceful degradation per the tasks-only path of the verify skill), not against a formal spec. This is consistent with how the work was scoped and is not itself a defect.
- C6's own documented nuance (storeKey not independently seeded/verified) remains an accepted, explicitly-flagged limitation -- flagging again here for visibility, not as a new finding.

## Final Verdict

PASS -- all 15 claimed fixes are genuinely present in code, backed by real tests, tsc --noEmit is clean, and 492/492 tests pass. No regressions detected in fixed-mode parity, hotkeys, or indicator tables.
