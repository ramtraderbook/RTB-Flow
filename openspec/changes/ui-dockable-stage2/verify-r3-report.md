# Verify Report — ui-dockable-fixes-r3 (Judgment-Day Round 3)

**Verdict: PASS WITH WARNINGS**

Branch `feat/ui-dockable-fixes-r3`, based on `master` `5723ef20`. 5 commits:
`7d43dca7`, `69772824`, `78c06eed`, `86c32073`, `f6d86c31`.

## Gates

| Gate | Result |
|---|---|
| `npm run typecheck` | 0 errors |
| `npm test` | 64 files / 540 tests passed (baseline was 64/516 — net +24, matches doc) |

## Per-fix compliance matrix

| Fix | Status | Evidence |
|---|---|---|
| R1 (hotkeys ignore focused controls) | PASS | `useHotkeys.ts` guard broadened to `button, select, textarea, input, a[href], summary, [contenteditable="true"], [role="button"], [data-drag-handle]`. New test: Space on focused `<button>` neither fires nor preventDefaults. Existing window/body-fire and drag-handle tests unaffected. |
| T-a (focus-hidden droppable) | PASS | `DockableColumn`'s `useDroppable({ disabled: !isVisible \|\| isFocusHidden })`; pure `focusScopedColVisible` masks non-focused columns, wired through `resolveDragEndEventAction`. |
| T-b (midpoint insertion) | PASS | `isDropBelow(activeRect, overRect)`; `resolveDragMove`/`resolveDragEndAction` insert after (`overIndex + 1`) when `isBelow`. |
| T-c (colVisible sanitization) | PASS | `loadColVisible()` falls back to `presetColVisible()` when `ALL_COLS.some((c) => merged[c])` is false; normal persisted value still honored (control test). |
| T-d (hidden-target guard) | PASS, legitimately re-verified | `resolveDragMove` rejects any `colVisible[targetColumn] === false`. The "superseded" test was renamed and its assertion changed from `res?.toIndex === 0` to `res === null` — a correction, not a weakening (new sibling-panel-overId rejection test added too). |
| T-e (sizing-scoped merge) | PASS | `mergePlacement` only keeps `size.height` when `def.sizing === 'grow'`; fixed-sizing panel drops it, grow-sizing keeps it (tested). |
| S1 (scalar colVisible subscribe) | PASS | `useUiStore((s) => !!s.colVisible[column])`. |
| S2 (resize highlight via state) | PASS | `resizeHover` state OR'd with `liveHeight !== null`; no more direct style mutation on mouseleave. |
| S3 (stale opacity) | PASS, honest | Global `useStore((s) => s.connected)` drives `opacity: connected ? 1 : 0.55` on PanelShell's content wrapper. Doc correctly discloses this is the GLOBAL WS signal, not true per-panel staleness — accurate, not overclaimed. |
| S4 (dead columnPanels removed) | PASS | Zero remaining references in `frontend/src` (grep confirmed). |
| S5 (style guide -> panelRegistry.ts) | PASS | `docs/FRONTEND_STYLE_GUIDE.md` §10.6 updated in all checked spots. |
| S6 (C6 storeKey wiring test) | PASS | New test seeds distinguishable data per storeKey and asserts no cross-bleed between AggressiveOrders instances. |
| S7 (jsdom base URL) | **WARNING — overclaim** | See below. |
| S8 (direct T1/T4/adapter tests) | PASS | `resolveDragEndEventAction` extracted + directly tested; `movePanel` T1 no-op cases directly tested; T4/T-d hidden-column rejection directly tested at the `resolveDragEndAction` layer. |
| R2 (scroll preservation mitigation) | PASS, honest | `PanelShell` tracks `scrollTop` per `panelId` in a module-level `Map`, restored via `useLayoutEffect`. Test proves restore across unmount+remount of same id, no bleed across ids. Doc explicitly (and correctly) discloses the nested-virtualized-scroll gap (AggressiveOrders/DomTable's own internal scroll) as unfixed and open — no test claims otherwise. |

### S7 finding detail (WARNING, not CRITICAL)

`vite.config.js` sets `test.environmentOptions.jsdom.url = 'http://localhost:3000/'`, with the doc
claiming this "silences" the "ambiguous/unparseable relative URL" noise from components doing
`fetch('/api/...')`.

Empirical test: ran the full suite with `--reporter=verbose` twice — once with the S7 config line,
once with it reverted to baseline (`5723ef20`'s `vite.config.js`). Both runs produced **exactly 24**
occurrences of `Failed to parse URL from /api/dom/passive-levels?preset=MEDIUM` (from
`PassiveLevelsTable.tsx`'s `fetch()` call), byte-identical. Root cause: the component calls the
**global** `fetch()`, which under Vitest/Node resolves relative URLs via undici — NOT via jsdom's
`window.location`/base URI. jsdom's configured base URL is therefore irrelevant to this specific
warning class.

**Conclusion**: the S7 change is harmless (zero regressions, 540/540 still green) but inert for its
stated purpose. Recommend either fixing the actual root cause (e.g. mock/stub `fetch` in test setup,
or make the component build an absolute URL in tests) or amending the doc to stop claiming this
silences the warning.

## Regression check

- Fixed-mode default (R10 byte-identity) tests: still pass, unchanged.
- Round-1 fix test labels (I1-I4, M1/M2, C1-C4, C6, T1, T4) still present and green within the 540/540 total.
- Normal (non-hidden-column, non-focus-mode) drag/hotkey paths unaffected — only new guard conditions
  were added; no existing passing scenario's assertion was loosened except the one legitimate T-d
  supersession documented above.

## Risks

- S7's inert config change should be corrected (fix root cause or amend the doc) before treating this
  round as fully closed — not blocking, since it causes no regression and is not user-facing.

## Final verdict

**PASS WITH WARNINGS** — 14/15 fixes verified genuinely applied with passing runtime evidence and no
regressions; 1 WARNING (S7 doc overclaim, inert fix, non-blocking).

next_recommended: sdd-archive
