# Verification Report - ui-dockable-layout

Change: ui-dockable-layout (UI Fase 2.1 - dockable Column 5 trading layout)
Mode: Full artifact set (proposal + spec + design + tasks + apply-progress)
Commits verified: cb3827c (Slice 1: store + flag), 7ed5afe (Slice 2: PanelShell + TradingPage UI)
Verdict: PASS WITH WARNINGS

## Task Completeness

All 16 tasks in tasks.md are marked done. Cross-checked against the actual diff (git show cb3827c --stat, git show 7ed5afe --stat) - every file listed was actually created or modified in the matching commit. No unchecked tasks. No CRITICAL here.

## Test Execution Evidence

cd frontend then run: npm test -- --run
Test Files: 36 passed (36)
Tests: 279 passed (279)

Baseline was 33 files / 255 tests before this change, net plus 3 files / plus 24 tests.

npx tsc --noEmit ran clean, exit 0. No build was run per repo rule.

## Spec Compliance Matrix (dockable-layout, R1-R7, 12 scenarios)

R1 fixed mode renders unchanged: PASS. Diff of TradingPage.tsx between the pre-change commit and HEAD shows the fixed branch (lines 550-556) is character for character the pre-change JSX, just re-indented inside a ternary branch. Covered at runtime by TradingPage.test.tsx lines 43-49 (asserts panel DOM order plus absence of drag and resize handle attributes).

R1 mode toggle persists: PASS. uiStore.test.js lines 126-133: setWorkspaceMode(dockable) then vi.resetModules plus fresh import shows workspaceMode is still dockable.

R2 reorder persists across reload: PASS. workspaceStore.test.ts lines 122-130: reorder(newOrder) then freshStore() re-reads localStorage and confirms order matches. Render-level reorder is separately covered by TradingPage.test.tsx lines 51-70.

R3 resize persists across reload: PASS. workspaceStore.test.ts lines 132-139: setSize(panelId, 400) then fresh reload reads back 400.

R4 workspace key isolated from visibility key: PASS. TradingPage.test.tsx lines 79-97 captures the visibleTables localStorage key baseline, performs reorder and setSize, asserts the visibility key is byte-unchanged and rtb.workspace.v1 is written. The inverse direction is not explicitly tested; see WARNING below.

R5 corrupt JSON falls back to defaults: PASS. workspaceStore.test.ts lines 57-64.

R5 unknown panel ID is ignored: PASS. workspaceStore.test.ts lines 66-78.

R5 new panel appears with defaults: PASS. workspaceStore.test.ts lines 80-92.

R6 reset restores defaults: PARTIAL. workspaceStore.test.ts lines 142-156 solidly covers reset() at the store level. The Reset layout button wiring in TradingPage.tsx lines 521-537 (onClick calling resetWorkspace) has no runtime-covering test - no test clicks the button. Source inspection confirms the wiring is correct and trivial, but per the hard rule that a spec scenario is compliant only when a covering test passed at runtime, the UI-invocation half of this scenario is UNTESTED.

R7 hidden table stays out of reorder list and reappears at last-known position: PARTIAL, UNTESTED at runtime. Source inspection (TradingPage.tsx lines 308-321, the dockableCol5Panels useMemo) confirms correct logic: filters by visibleTables and revealedIds first, then sorts survivors by workspaceOrder; hiding a table removes it from dockableCol5Panels while workspaceOrder still retains its panelId, so re-showing it restores its last position. However, no test exercises hide, reorder, show, reappears-at-position end-to-end. TradingPage.test.tsx only tests the isolated-storage-key half of R4/R7 composability, not the actual DOM-list membership and reappearance behavior.

Scenario tally: 10 of 12 scenarios have a passing runtime-covering test; 2 (R6 UI click-path, R7 hide/show DOM behavior) are verified only by source inspection, not by an executing test. These count as WARNING-level gaps, not CRITICAL, because the underlying logic is already covered indirectly, and both are small, single-purpose, low-complexity code paths where a bug would be visually obvious in manual smoke testing.

## Design Coherence

All design.md decisions were checked against code and matched with no deviations:
- dnd-kit core+sortable+utilities deps match exactly the pinned versions in design.md; no react-grid-layout was introduced.
- Resize persists on pointerup only (PanelShell.tsx lines 52-74): pointermove only updates local state, pointerup is the sole call site of setSize.
- workspaceMode lives in uiStore, not workspaceStore, matching the design stated rationale.
- Isolated persist key rtb.workspace.v1 confirmed in workspaceStore.ts.
- Fixed path is a conditional branch (not an always-wrap); PanelShell only mounts in the dockable branch.
- Per-panelId size selector in PanelShell avoids sibling re-renders as designed.
- PANEL_REGISTRY hoisted from COLUMN5_TABLES is the single source of truth, referenced by both TradingPage and workspaceStore.

## Acceptance Criteria (tasks.md) Cross-Check

AC1 fixed default, byte-identical Column 5 JSX: PASS
AC2 mode toggle persists: PASS
AC3 dockable reorder persists: PASS
AC4 dockable resize persists: PASS
AC5 isolated rtb.workspace.v1 key: PASS
AC6 corrupt/missing state degrades gracefully: PASS
AC7 unknown IDs dropped, new panels default, customizations preserved: PASS
AC8 Reset layout restores defaults plus clears key: PARTIAL (store-level PASS, button-click path untested)
AC9 no table removed; hidden tables excluded/restored: PARTIAL (logic correct by inspection, no runtime DOM test for hide/show reappearance)
AC10 npm test green: PASS, 279/279
AC11 no backend/backend_nautilus files touched: PASS, confirmed via git diff (empty diff)

## Issues

### CRITICAL
None.

### WARNING
1. R6 UI wiring untested at runtime. The Reset layout button onClick is not exercised by any test (only the underlying store reset() action is tested directly). Low risk (one-line handler) but leaves a gap between the acceptance criterion and its test coverage.
2. R7 hide/reorder/reappear DOM behavior untested at runtime. The scenario is only verified by source inspection and the composability (localStorage-key) test, not by a test that actually toggles visibleTables, checks DOM absence, re-toggles, and checks reappearance and position.
3. onDragEnd computes drag indices against the full workspaceOrder, not the currently-rendered dockableCol5Panels subset (TradingPage.tsx lines 326-329). This is intentional per apply-progress Learned note (keeps hidden panels stored position stable) and is architecturally consistent with R7, but a regression here (for example an off-by-one when hidden panels are interspersed with visible ones) would not be caught by any existing test, since all reorder tests use the full-visible 4-panel default set. Recommend a follow-up test with a hidden panel present during a reorder operation.

### SUGGESTION
1. Consider adding the two missing runtime tests identified above (R6 button click via fireEvent.click, R7 hide-reorder-show DOM assertions) in a small follow-up commit - both are cheap and would close the only gaps in an otherwise thorough test suite.
2. apply-progress claim of 36 test files / 279 tests was independently reproduced exactly by this verification run - no discrepancy found.

## Final Verdict

PASS WITH WARNINGS. All 16 tasks complete and code-verified against commits. 10/12 spec scenarios have runtime-covering tests; the remaining 2 (R6 button wiring, R7 hide/show DOM reappearance) are correct by source inspection but lack executing tests - WARNING, not CRITICAL, given their low complexity and the existing indirect coverage of their building blocks. Full Vitest suite green (279/279), tsc --noEmit clean, zero backend/backend_nautilus files touched, fixed-mode render confirmed byte-identical to pre-change via diff inspection. Safe to proceed to archive; the two WARNING items are recommended (not blocking) follow-up test additions.
