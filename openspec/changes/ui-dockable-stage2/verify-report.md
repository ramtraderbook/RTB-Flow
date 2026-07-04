# Verification Report -- ui-dockable-stage2

**Mode**: full artifacts (proposal/spec/design/tasks/apply-progress all present).
**Verified against**: worktree .worktrees/ui-dockable-stage2, commits ede1a0f..88e10d9 vs Stage 1 tip 2b14764.

## Task Completeness

All 5 slices + Critical Task G.1-G.3 in tasks.md are checked [x]. Verified against actual code, not just checkboxes.

## Test Execution Evidence

```
cd frontend && npm test
Test Files  37 passed (37)
Tests       314 passed (314)
```
Matches AC9. Independently re-run by this verify pass, not just trusting apply-progress claims.

Additional evidence gathered (not part of the delivered suite):
- npx tsc --noEmit -p . on the frontend project surfaces 5 real type errors (see Correctness Issues below). The project has no tsc/typecheck npm script and CLAUDE.md forbids running npm run build, so this was never going to be caught by npm test (Vitest uses esbuild transform, no type-checking) -- but it is real, reproducible evidence of latent breakage in this diff.
- A disposable Vitest spec (created and deleted during this verification, not part of the deliverable) empirically proved that importing workspaceStore.ts with only a Stage-1 rtb.workspace.v1 key present in localStorage immediately writes rtb.workspace.v2 at module-evaluation time -- before any workspaceMode check. See R10 finding below.

## Spec Compliance Matrix

| Req | Scenario | Status | Evidence |
|---|---|---|---|
| R2 | Reorder any column, persists | PASS | reorderInColumn pure reducer + persist path (workspaceStore.ts:277-299,334-339); unit tests workspaceStore.test.ts:89-116; component test via handleDockDragEnd same-column path (TradingPage.tsx:560-570). |
| R3 | Resize any grow panel, persists | PASS | PanelShell.tsx pointerup-only setSize call (109-123); setSize reducer clamps [MIN,MAX], no-ops for fixed sizing (workspaceStore.ts:307-321); tests workspaceStore.test.ts:118-140, PanelShell.test.tsx. |
| R4 | Dedicated versioned key, isolated from colVisible | PASS | rtb.workspace.v2 distinct from rtb.dashboard.colVisible.v1 / rtb.column5.visibleTables.v2; isolation test workspaceStore.test.ts:222-237, TradingPage.test.tsx:234-248. |
| R4 | Stage 1 order-only migrates | PASS functionally, see R10 caveat | migrateV1ToV2 (workspaceStore.ts:190-217); test workspaceStore.test.ts:142-165. Migration logic is correct, but see R10: it also fires in fixed mode (spec gap, not a functional bug). |
| R5 | Corrupt/partial/unknown-id/out-of-range degrades gracefully, all columns | PASS | mergePlacement/loadPlacementV2 try/catch, per-field fallback (workspaceStore.ts:110-160); tests workspaceStore.test.ts:179-221; component-level corrupt-state test TradingPage.test.tsx:68-73. |
| R6 | Reset restores all columns, clears key | PASS | reset() (workspaceStore.ts:353-358); UI button wired both in dockable branch and Stage-1 col5 sub-branch (TradingPage.tsx:787-793, 841-846); tests workspaceStore.test.ts:257-268, TradingPage.test.tsx:250-266. |
| R7 | No table removed; composes with visibility | PASS | Registry covers all 25 panels (3+2+2+3+15) matching Stage 1 col5 set + cols 1-4 current fixed panels; columnPanels() gates on colVisible first (TradingPage.tsx:269-274); test TradingPage.test.tsx:234-248. |
| R8 | Cross-column move + persists | PASS | movePanel reducer (workspaceStore.ts:252-269), onDragOver/onDragEnd wiring (TradingPage.tsx:530-576); unit test workspaceStore.test.ts:47-88; persistence-across-reload test workspaceStore.test.ts:240-247. |
| R8 | Moved panel keeps id/content | PASS | PanelCell/PanelShell keyed by stable panelId, id=def.panelId unchanged by column (TradingPage.tsx:52-61); no remount (transform-based DnD). |
| R9 | All panels preserved, default dockable equals fixed order | PASS | Registry entries for cols 1-4 match Stage-1 fixed JSX 1:1 (component, props, order) -- verified directly (see R10 diff below); test TradingPage.test.tsx:99-112. |
| R10 | Fixed mode byte-identical, unaffected by any placement state | PARTIAL -- WARNING | See detailed writeup below the table. |
| R11 | Empty column droppable, receives panel back | PASS | Column always renders its useDroppable wrapper regardless of defs.length (DockableColumn, TradingPage.tsx:283-334); test TradingPage.test.tsx:124-157. |
| R12 | Deep-link/focus/hotkeys/colVisible/ErrorBoundary preserved after moves | PASS | columnForPanel mode-aware (TradingPage.tsx:233-241); tests TradingPage.test.tsx:159-231. |

### R10 detail

JSX render content is confirmed byte-identical: a whitespace-normalized diff of the current fixed-mode block against Stage 1 tip 2b14764 produces zero differing lines, verified directly by this verify pass rather than trusting apply-progress claims alone.

However, the explicit scenario clause "no placement read/migration/write occurs for the fixed path" is violated in practice. workspaceStore.ts's create() call runs load() synchronously at module import time, independent of workspaceMode. This was confirmed empirically with a disposable test: seeding localStorage with a v1-only value and then importing workspaceStore causes an immediate write of rtb.workspace.v2, before any mode check runs. Because TradingPage.tsx imports workspaceStore unconditionally at the top of the file, this migration write happens even when the app renders in fixed mode and the user never enters dockable mode.

No existing test asserts that the v2 key stays absent when rendering in fixed mode with only v1 present -- this half of the R10 scenario has no passing covering test and is objectively false when checked. Render output itself is unaffected (fixed-mode rendering never reads back from placement), so this is not a visual or behavioral regression, but it is a literal, testable violation of the written scenario text.

Net spec verdict: 15 of 16 scenario groups fully PASS; 1 (R10's "no migration/write" clause) is a documented, empirically-confirmed gap that does not affect the rendering guarantee that actually matters for trading-terminal safety.

## Correctness Issues Found (beyond spec scenarios)

1. WARNING -- broken dead-code references from the Stage-1 col5 sub-branch. Slice 2 removed reorderVisibleWithinFull, order, and reorder from workspaceStore.ts public API, but TradingPage.tsx still imports/destructures them (TradingPage.tsx:7, 352-353, 511) inside the untouched Stage-1 col5 ternary on workspaceMode -- which is provably dead code once nested inside the new outer workspaceMode === 'fixed' guard (TypeScript itself flags the inner comparison as having no overlap, confirming it can never be true). Functionally harmless -- never invoked, all tests pass -- but npx tsc --noEmit -p . fails with 5 errors, 3 of which trace to this dead reference (TS2614, 2x TS2339). This is a maintenance hazard: any future edit that removes or renames this dead branch, or any CI step that runs tsc, will break on code that today's npm test cannot see.
2. WARNING -- type-safety regression in columnForPanel. Its return type is number | null, but it is passed straight into useUiStore.getState().showColumn(col) (TradingPage.tsx:590) whose parameter type is the narrower ColumnId (1|2|3|4|5). tsc flags this as TS2345. Runtime is safe today because registry values are always 1-5, but the type contract is no longer honored.
3. Both issues above are invisible to npm test (Vitest/esbuild does not type-check) and to the project's "never build" convention -- they were not going to surface without an explicit tsc --noEmit pass, which this verify phase ran deliberately.

## Design Coherence

Matches design.md closely: dnd-kit multiple-containers, single PANEL_REGISTRY, flat placement shape keyed by panelId, new rtb.workspace.v2 key with v1 left intact, fixed render literally unedited content-wise, sizing-gated resize handle. One deviation not called out in design.md: the skipPersist / persistNow() addition, needed for "persist once on dragend" -- reasonable, and already flagged honestly in apply-progress. Commit count (6, not 5) is a scope-organization deviation, not a missing-work gap -- already self-reported in apply-progress and confirmed consistent with the actual commit log.

## Issues Summary

- CRITICAL: none blocking functional correctness or test-suite health.
- WARNING (3):
  1. R10's explicit "no migration/write in fixed mode" scenario is not honored -- the v1 to v2 migration write fires on module import regardless of mode -- and has no covering test either way.
  2. Dead-code references (reorderVisibleWithinFull, s.order, s.reorder) left in the Stage-1 col5 ternary are broken against the current workspaceStore.ts API; only harmless because the branch is unreachable, confirmed by tsc itself flagging the guard condition as impossible.
  3. columnForPanel's widened return type (number | null) breaks the showColumn(ColumnId) call's type contract.
- SUGGESTION (1): task 5.11's manual npm run dev smoke check was explicitly not run (no interactive browser available in this environment) -- already flagged honestly in apply-progress; recommend running it manually before merge given the DnD/resize UX cannot be fully proven by jsdom-based tests.

## Verdict

PASS WITH WARNINGS. All 5 slices plus the Critical Task guard are implemented, all tasks.md items are genuinely done and not just checked, the full Vitest suite is green at 314/314 (independently re-run by this verify pass), and the load-bearing R10 rendering guarantee (byte-identical fixed-mode JSX) is independently confirmed via a direct whitespace-normalized diff against Stage 1's tip. The three WARNINGs above are real but non-blocking for merge: none regress current user-facing behavior or break the test suite; they are technical-debt and type-safety findings that should be cleaned up in a fast-follow. Recommended follow-ups: (a) either remove the dead Stage-1 col5 ternary and its orphaned handler entirely, or restore compatible exports from workspaceStore; (b) gate workspaceStore's load()/migration behind an explicit "first dockable-mode entry" trigger if strict R10 compliance is required; (c) narrow columnForPanel's return type to ColumnId | null. Given the design's own recommendation, judgment-day (fresh adversarial review) is still advised before merge given the trading-terminal-critical nature of the fixed-mode path.
