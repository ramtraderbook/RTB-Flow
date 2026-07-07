# UI Dockable — Judgment-Day Round 3 Fixes

Surgical fixes on the already-shipped Complete Dockable Trading Layout (UI
Fase 2.1 / `ui-dockable-stage2`). Applied directly on branch
`feat/ui-dockable-fixes-r3` (worktree `.worktrees/ui-dockable-fixes-r3`),
based on remote `master` `5723ef20`, NOT as a new SDD change.

Gates: `npm run typecheck` → 0 errors. `npm test` → 64 files / 540 tests
green (baseline was 64 files / 516 tests before this round; net +24 tests).

## Group 1 — hotkeys ignore focused interactive controls (generalize M2)

- **R1 (fixed, WARNING real)**: `useHotkeys`'s guard only bailed out for a
  dnd-kit drag handle (`[data-drag-handle]`, the original M2 fix). A global
  single-key hotkey (e.g. Space -> pause tape) still fired AND had its own
  `preventDefault()` applied while focus sat on any OTHER normal interactive
  control — e.g. Space on the focused "⚙ Tablas" button both toggled tape
  pause and suppressed the button's own activation. Broadened the guard
  (`useHotkeys.ts`) to bail out whenever the event target is (or is inside)
  `button, select, textarea, input, a[href], summary,
  [contenteditable="true"], [role="button"], [data-drag-handle]`.
  - Test: `useHotkeys.test.jsx` — new case mounts the hook with focus on a
    plain `<button>` and asserts Space neither invokes the callback nor sets
    `defaultPrevented`.

## Group 2 — dnd correctness: focus-hidden droppable + midpoint insertion

- **T-a (fixed, teórico)**: in focus mode (`effectiveFocusedCol !== null`),
  columns hidden by focus kept their `useDroppable` ENABLED — a drop could
  still (in principle) land in a focus-hidden column. `DockableColumn` now
  also disables its droppable when focus mode is active and it isn't the
  focused column (`disabled: !isVisible || (focusedColumn !== null &&
  focusedColumn !== column)`). `handleDragEnd` additionally resolves against
  a focus-scoped `colVisible` (new pure helper `focusScopedColVisible`) so
  the pure resolver layer enforces the same rule as the UI layer (defense in
  depth with T-d below).
  - Test: `TradingPage.test.tsx` — unit tests for `focusScopedColVisible`
    plus a combined test showing `resolveDragEndAction` no-ops a drop
    targeting a focus-hidden column when fed the scoped `colVisible`.
- **T-b (fixed, teórico)**: a cross/same-column drop onto a sibling panel
  always inserted BEFORE it (`toIndex = overIndex`), ignoring which half of
  the panel the pointer landed on. `resolveDragMove`/`resolveDragEndAction`
  now accept an optional `isBelow` flag; when true, the resolved index is
  `overIndex + 1` (insert after) instead of `overIndex` (insert before). The
  flag is derived by a new pure helper, `isDropBelow(activeRect, overRect)`,
  comparing the active/over rects' vertical midpoints — the `handleDragEnd`
  adapter derives it from dnd-kit's `active.rect.current.translated` /
  `over.rect`.
  - Test: `workspaceStore.test.ts` (`resolveDragMove` before/after with
    `isBelow`) + `TradingPage.test.tsx` (`isDropBelow` unit tests, and an
    end-to-end adapter test via `resolveDragEndEventAction`).

## Group 3 — store robustness: colVisible all-hidden, hidden-target guard, sizing height

- **T-c (fixed, teórico)**: `uiStore.ts`'s `loadColVisible()` merged a
  persisted blob with no sanitization — a persisted all-`false` blob (hand-
  edited localStorage, or a hypothetical future bug) reloaded into a blank
  dashboard. It now falls back to the same width-based preset used on a
  genuine first load whenever the merged result has ZERO visible columns.
  - Test: `uiStore.test.js` — fresh-module test seeding an all-`false`
    persisted value asserts at least one column comes back visible; a
    control test confirms a normal (at-least-one-visible) value is still
    honored as-is.
- **T-d (fixed, teórico)**: `resolveDragMove` trusted any resolved
  `targetColumn` blindly — a hidden target (`colVisible[targetColumn] ===
  false`, whether via a `colVisible` preset or, from T-a, focus mode) was
  still accepted, and the caller could dispatch a real `movePanel` into a
  column the user cannot see. `resolveDragMove` now rejects (`null`) any
  resolution whose target column is explicitly hidden — the single choke
  point both a real drag and any future/direct caller go through.
  - Test: `workspaceStore.test.ts` — rejects both a `col-N` container drop
    and a sibling-panel drop into a hidden column; the pre-existing test that
    asserted a stale "empty-list index" behavior for a hidden column was
    updated to assert `null` instead (the fix supersedes it).
- **T-e (fixed, teórico)**: `mergePlacement` kept/merged a persisted
  `size.height` regardless of the panel's registry `sizing` — a
  `'fixed'`-sizing panel (e.g. OB Depth, Volume Analysis, Trade Activity,
  Whale Percentiles) can never actually apply a resize (`setSize` is already
  a no-op for it), so a lingering `size` for one was dead/stale weight in
  every persisted placement blob. Only `'grow'`-sizing panels keep a merged
  `size` now.
  - Test: `workspaceStore.test.ts` — a persisted size for a fixed-sizing
    panel (`panel-obdepth`) is dropped on merge; a grow-sizing panel
    (`panel-dom`) keeps its persisted size.

## Group 4 — perf, a11y, cleanup, docs, test coverage

- **S1 (fixed, perf)**: `DockableColumn` subscribed to the WHOLE `colVisible`
  object (`useUiStore((s) => s.colVisible)`), so toggling ANY one column
  re-rendered all 5 `DockableColumn`s. It now subscribes to a scalar,
  column-scoped slice (`useUiStore((s) => !!s.colVisible[column])`) —
  toggling one column's visibility only re-renders that column.
  `col5PanelVisible`'s own identity churn was left as-is: it only changes
  when `visibleTables`/`revealedIds` actually change (an explicit user
  action on the "Tablas" picker, not a hot-path render), and is already
  memoized on those exact dependencies — further stabilization (e.g. keying
  off individual panel ids) was judged not worth the added complexity for a
  cold, user-initiated code path. Documented here rather than silently
  dropped.
- **S2 (fixed, cosmetic)**: `PanelShell`'s resize-handle hover highlight was
  driven by directly mutating `e.currentTarget.style.background` on
  `onMouseEnter`/`onMouseLeave` — a fast resize drag that slides the pointer
  off the 6px-tall handle mid-drag fired `onMouseLeave` and cleared the
  highlight even though the resize was still active. Highlight is now driven
  by React state: `resizeHover` (hover) OR'd with `liveHeight !== null` (an
  active resize in progress), so the highlight survives the whole drag
  regardless of where the pointer wanders.
- **S3 (fixed, minimal/global version — see honesty note)**: the style
  guide's "WS disconnected -> reduced opacity" rule had no dockable-panel
  equivalent. `PanelShell`'s content wrapper now applies `opacity: connected
  ? 1 : 0.55` off the SAME global `useStore((s) => s.connected)` flag
  `Header.tsx` already uses for its LIVE/OFFLINE status — applied uniformly
  to every dockable panel. **Honesty note**: this is the GLOBAL WS-connection
  signal, not a true per-panel/per-indicator staleness signal (which would
  require wiring each indicator's own freshness tracking through
  `PanelShell` — materially larger and riskier than a surgical fix). Judged
  the minimal consistent version per the task's own escape hatch ("if wiring
  a per-panel stale signal is out of scope/risky, implement the minimal
  consistent version and note it").
  - Test: `PanelShell.test.tsx` — asserts opacity 0.55 while disconnected,
    1 while connected.
- **S4 (fixed, cleanup)**: removed the dead `columnPanels()` helper in
  `TradingPage.tsx` (confirmed zero callers before removal — the comment
  above it already noted it was superseded by `DockableColumn`'s own
  shallow-compared subscription).
- **S5 (fixed, docs)**: `docs/FRONTEND_STYLE_GUIDE.md` §10.6 referenced the
  removed `COLUMN5_TABLES` array and `TradingPage.jsx` — both stale (Stage 2
  hoisted the registry to `frontend/src/config/panelRegistry.ts` and the
  file is `.tsx`). Updated all three references (orden canónico, picker
  persistence, "cambiar defaults") to point at `PANEL_REGISTRY` /
  `panelRegistry.ts`, and added a note under "Reglas actuales de composición
  del layout" that dockable mode makes the registry's default order/column
  user-overridable (not a fixed constraint).
- **S6 (fixed, test)**: the existing C6 parity test only asserted static
  labels/thresholds distinguish the two `AggressiveOrders` instances — a
  bug that wired BOTH instances to the SAME `storeKey` would still pass it.
  Added a test that seeds `aggressiveOrders`/`whaleOrders` with
  distinguishable order data (different prices) and asserts each panel's
  rendered rows show ONLY its own slice's data.
- **S7 (REVERTED — the original fix was empirically INERT, correction below)**:
  the original entry claimed `vite.config.js`'s
  `test.environmentOptions.jsdom.url` silences `fetch('/api/...')` relative-URL
  warnings. That claim was never verified against actual test output and does
  not hold: every test in the suite that calls `fetch('/api/...')` stubs
  `global.fetch`/`globalThis.fetch` directly (`CachePanel.test.jsx`,
  `RobustnessPanel.test.jsx`, `NautilusPanel.test.jsx`,
  `useStrategyTrades.test.ts`, etc.) — the REAL `fetch`/undici implementation
  that would resolve a relative URL against jsdom's base (and warn if that
  fails) never runs in this suite at all, so `jsdom.url` has nothing to
  silence. Verified empirically: running the full suite with the
  `environmentOptions.jsdom.url` block commented out produces byte-identical
  results (`Test Files 64 passed (64)` / `Tests 545 passed (545)`, ZERO
  `Failed to parse URL` or other URL-parse warnings either WITH or WITHOUT the
  config) — the config change is provably inert either way. Since there was no
  actual reproducing warning to silence, and adding config that changes
  nothing is worse than no config, the block has been **removed** from
  `vite.config.js`. If a real `fetch`-relative-URL warning surfaces later (e.g.
  a future test exercises an unmocked `fetch`), the correct fix is at the
  call site (undici resolves relative URLs against `fetch`'s own base option
  or the Node process's URL context — NOT jsdom's `window.location`, which
  only backs `new URL(...)`/`window.location`-relative resolution, a distinct
  code path from `fetch`).
- **S8 (fixed, coverage)**: added direct tests that were previously only
  covered indirectly:
  - T1 (`movePanel` out-of-range/non-integer `targetColumn` -> no-op) —
    previously only exercised via a corrupt-localStorage merge scenario.
  - T4 (a `colVisible`-hidden column never resolves a drag action) — now
    explicitly asserted at the `resolveDragEndAction` layer (labeled
    `T4/T-d` since T-d's guard is what makes this hold).
  - `handleDragEnd`'s own adapter glue — extracted to an exported,
    directly-testable `resolveDragEndEventAction(event, placement,
    colVisible, focusedColumn)` (constructs the focus-scoped `colVisible`,
    computes `isBelow`, calls `resolveDragEndAction`); `handleDragEnd` itself
    is now a two-line caller. Tested with a hand-built `DragEndEvent`-shaped
    object (jsdom has no reliable pointer-drag simulator, per the design's
    existing Testing Strategy note).

## Group 5 — heavy-panel remount mitigation on cross-column drop (R2)

- **R2 (mitigated, WARNING real — see limitation below)**: dropping a panel
  into a DIFFERENT column reparents its subtree (each column is its own
  `SortableContext` under a distinct `<div data-col>`), so React unmounts
  and remounts the panel — losing its scroll position and any other
  purely-local UI state. A full remount-free rearchitecture (single flat
  container spanning all 5 columns, no per-column `SortableContext`) would
  remove this entirely, but is a HIGH-RISK change to the core render
  structure the whole dockable feature is built on — explicitly out of scope
  for a surgical round-3 fix.

  **Mitigation implemented**: `PanelShell` now tracks every panel's own
  content-wrapper `scrollTop` continuously (an `onScroll` handler writing
  into a module-level `Map<panelId, number>`, not just captured once at drag
  end) and restores it via `useLayoutEffect` immediately after mount — so
  whichever `scrollTop` was last recorded for a `panelId` survives an
  unmount + fresh mount of that same id (exactly what a cross-column move
  produces).

  **Known limitation (honest, not silently dropped)**: this ONLY covers
  `PanelShell`'s OWN wrapper div. Several heavy panels manage their OWN
  NESTED scroll container internally — e.g. `AggressiveOrders`/`DomTable`'s
  virtualized row list scrolls its own inner div, not `PanelShell`'s
  wrapper. For those, `PanelShell`'s wrapper typically isn't the element
  that actually scrolls in practice, so this mitigation does NOT restore
  their internal scroll position across a cross-column move. A complete fix
  for those specific components would require either (a) wiring each such
  component to accept/report an external scroll-position ref (per-component
  changes, several files, real coordination surface), or (b) the full
  remount-free rearchitecture mentioned above. Both are larger and riskier
  than this surgical round — documented here as the honest boundary of what
  Group 5 actually fixes, per the task's own escape hatch for R2.
  - Test: `PanelShell.test.tsx` — asserts the wrapper's `scrollTop` survives
    an unmount + remount of the SAME `panelId`, and does NOT bleed into a
    DIFFERENT `panelId`'s fresh mount. No test exists (or is claimed) for the
    nested-virtualized-scroll-container gap above — that gap is real and
    open.

## Round 3 — T-b regression fix (both blind judges converged)

Two independent blind judgment-day reviews both flagged the SAME regression
introduced by the original T-b fix above: same-column FORWARD reorders were
either off-by-one or a silent no-op.

- **Root cause**: `resolveDragMove` (`workspaceStore.ts`) computes `toIndex`
  in **PRE-removal** list coordinates — for a same-column drag, `siblings`
  (from `orderedPanelIds`) still includes `activeId` at its original
  `fromIndex`. But `reorderInColumn`, the reducer that actually applies the
  move, does `ids.splice(fromIndex, 1)` (remove) **THEN**
  `ids.splice(toIndex, 0, moved)` (reinsert) against that ALREADY-SHRUNK
  array. For a FORWARD move (`fromIndex < toIndex`), the removal shifts every
  index at/after `fromIndex` down by one — so the literal pre-removal
  `toIndex` lands one slot too far right. In the worst case (dropping on the
  LOWER half of the LAST panel in a column, `overIndex + 1 === siblings
  .length`), the pre-removal index equals `siblings.length`, which is
  OUT OF BOUNDS in `reorderInColumn`'s post-removal (shorter) array —
  `reorderInColumn`'s own out-of-range guard then silently returns the
  placement unchanged. Net effect: forward same-column drops either landed
  one slot short of intent, or were a silent no-op.
- **Fix**: `resolveDragMove`'s same-column branch now converts the raw
  pre-removal insert index to post-removal coordinates before returning it:
  ```ts
  const raw = isBelow ? overIndex + 1 : overIndex
  toIndex = sameColumn && fromIndex < raw ? raw - 1 : raw
  ```
  Backward moves (`fromIndex >= raw`) are unaffected — the removal happens
  AFTER the target slot in the original list, so post-removal indices there
  don't shift. The cross-column `movePanel` path is untouched: its sibling
  list is built from the target column's OTHER panels and never contains
  `activeId`, so it was never subject to this shift and needed no change.
- **Test-quality root cause (why the regression shipped green)**: the
  original T-b tests (`workspaceStore.test.ts`'s `resolveDragMove`/
  `resolveDragEndAction` describe blocks, and the S8 adapter test in
  `TradingPage.test.tsx`) asserted ONLY the raw `toIndex`/`fromIndex` value
  `resolveDragMove`/`resolveDragEndAction`/`resolveDragEndEventAction`
  returned — none of them ever APPLIED that action through the real reducer
  (`reorderInColumn`/`movePanel`) and checked the resulting panel order. That
  enshrined the broken pre-removal index as "correct" from the test's point
  of view, even though it produced the wrong (or a no-op) final order when a
  real drag actually dispatched it.
- **Test fix (strengthened to the consumer contract)**: every affected test
  now either applies the resolved action through `reorderInColumn`/
  `movePanel` and asserts the FINAL `orderedPanelIds(...)` order, or is
  supplemented by a new end-to-end case that does. New/updated coverage
  (all in `workspaceStore.test.ts` unless noted):
  - forward + upper half (insert BEFORE the target) — `panel-signals` onto
    `panel-trades`' upper half -> `[volume, signals, trades]`.
  - forward + lower half, dropping onto the LAST panel in the column (the
    previously-silent no-op case) — `panel-signals` onto `panel-trades`'
    lower half -> `[volume, trades, signals]` (was a no-op before the fix).
  - backward + upper half — `panel-trades` onto `panel-signals`' upper half
    -> `[trades, signals, volume]`.
  - backward + lower half — `panel-trades` onto `panel-signals`' lower half
    -> `[signals, trades, volume]`.
  - cross-column + lower half (regression-checks the unaffected `movePanel`
    path) — `panel-dom` (col 2) onto `panel-signals`' (col 4) lower half ->
    `panel-dom` lands immediately after `panel-signals` in column 4.
  - `TradingPage.test.tsx`'s S8 adapter test (`resolveDragEndEventAction`,
    "resolves isBelow from the active/over rect midpoint") — corrected from
    asserting the broken pre-removal `toIndex: 3` (an out-of-range value that
    would have been a silent no-op through `reorderInColumn`) to the correct
    post-removal `toIndex: 2`, and extended to apply the action through
    `reorderInColumn` and assert the final `orderedPanelIds` order.
- **Verification**: `npm run typecheck` — 0 errors. `npm test` — 64 files /
  545 tests passed (540 baseline + 5 new end-to-end order-assertion cases).
