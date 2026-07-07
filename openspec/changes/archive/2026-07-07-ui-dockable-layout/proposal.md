# Proposal: Dockable Trading Layout (UI Fase 2.1)

## Intent

`TradingPage.tsx` is a fixed 5-column CSS grid: columns 1–4 are hardcoded JSX stacks, column 5 is data-driven (`COLUMN5_TABLES`). Users can only toggle column/table **visibility** — there is no panel **order/position/size** state anywhere. Traders want a dockable workspace (drag/move/resize panels) that survives reload, so each operator (scalping, depth, research) can shape their own terminal. UI is product priority #3, so this MUST be incremental and reversible, never a big-bang rewrite.

## Scope

### In Scope (Stage 1 — reversible slice)
- `workspaceMode: 'fixed' | 'dockable'` flag in `uiStore`, **default `fixed`** (nothing changes unless opted in).
- New panel-layout store persisting **order + size** per panel to `localStorage` `rtb.workspace.v1` (separate from `colVisible.v1` / `column5.visibleTables.v2`).
- Make Column 5 the first dockable surface: drag-to-reorder + resize its existing array-driven panels.
- Shared `PanelShell` / panel-registry abstraction so columns 1–4 can be described declaratively **later** (foundation only, no forced migration now).
- Add one drag/resize dependency (recommend `dnd-kit` — lighter + a11y).
- "Reset layout" control; Vitest coverage for persistence + reorder/resize logic.

### Out of Scope
- **Stage 2**: full cross-workspace docking of columns 1–4 (requires refactoring hardcoded JSX to data-driven arrays).
- Fase 2.2 responsive breakpoints / removing horizontal scroll.
- Removing or consolidating any indicator table (the moat — never touched).
- Any `backend/` or `backend_nautilus/` change; multi-monitor / pop-out windows.

## Capabilities

### New Capabilities
- `dockable-layout`: Persisted, opt-in workspace where panels can be reordered and resized; defaults to today's fixed layout.

### Modified Capabilities
- None (column-visibility behavior is preserved as-is; no existing spec changes).

## Approach

Staged, flag-gated. **Altitude decision (frame, decide in design):** (A) reorder-only in col5 — cheap, fits current array; (B) full react-grid-layout across all columns — high risk, needs cols 1–4 refactor + position store. **Recommend the phased path**: Stage 1 ships a genuine dockable slice (reorder + resize) on the already-data-driven Column 5 behind `workspaceMode`, plus the layout-store + `PanelShell` foundation. `fixed` mode renders the exact current JSX untouched. Stage 2 (deferred) migrates columns 1–4 into the registry for true cross-column docking.

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `frontend/src/stores/uiStore.ts` | Modified | Add `workspaceMode` flag + persistence |
| `frontend/src/stores/workspaceStore.ts` | New | Panel order/size state, `rtb.workspace.v1` |
| `frontend/src/pages/TradingPage.tsx` | Modified | Conditional dockable render for col5; fixed path unchanged |
| `frontend/src/components/layout/PanelShell.tsx` | New | Draggable/resizable panel wrapper + registry |
| `frontend/package.json` | Modified | Add `@dnd-kit/*` |
| `frontend/src/**/*.test.tsx` | New | Store + reorder/resize tests (Vitest) |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| Scope creep into full cross-column docking | High | Hard Stage 1/2 split; cols 1–4 stay JSX |
| Dockable regresses current layout | Med | `fixed` default; dockable is additive/opt-in |
| Corrupt persisted layout breaks render | Med | Defensive merge + Reset control (mirror col5 pattern) |
| Drag lib bundle/perf cost | Low | Single lib (`dnd-kit`); loaded only in dockable mode |

## Rollback Plan

Additive and reversible: set `workspaceMode` default `fixed` (or remove the flag) → `TradingPage` renders today's exact grid. Remove `workspaceStore`, `PanelShell`, the `@dnd-kit` dep and new tests. No backend, no migration, no shared state touched; `rtb.workspace.v1` is a new isolated key.

## LEGACY vs CANÓNICO / Fidelity

**CANÓNICO frontend only.** No `backend/` (LEGACY) or `backend_nautilus/` change. Zero impact on backtest determinism, parity, or wall-clock fidelity — pure presentation-layer UI state.

## Open Questions (for design/spec)

- Is intra-column reorder + resize enough for v1, or is cross-column drag a hard requirement? (drives Stage-1 vs Stage-2 boundary)
- `dnd-kit` vs `react-grid-layout` vs CSS-only resize — decide in design.

## Success Criteria

- [ ] `workspaceMode` defaults to `fixed`; existing layout byte-for-byte unchanged when off.
- [ ] In `dockable` mode, col5 panels reorder + resize; layout persists across reload.
- [ ] Reset control restores defaults; corrupt storage degrades gracefully.
- [ ] No indicator table removed; no backend touched.
- [ ] `cd frontend && npm test` green.
