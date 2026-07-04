# Proposal: Complete Cross-Column Dockable Layout (UI Fase 2.1 — Stage 2)

## Intent

Stage 1 shipped an opt-in `workspaceMode: 'dockable'` where **only Column 5** (already data-driven) reorders + resizes. Columns 1–4 remain hardcoded JSX stacks, so a trader still cannot move a panel **between** columns or reshape the left side of the terminal. Stage 2 delivers the COMPLETE feature: drag/move ANY panel across the whole workspace (cross-column), reorder, resize, persist, reset. This requires converting the hardcoded columns 1–4 into the same registry + placement model Stage 1 established for Column 5. `fixed` mode (default) stays byte-identical.

## Scope

### In Scope
- Extend `panelRegistry` to describe ALL panels (col1–5) with `defaultColumn`, order, size, and per-panel sizing kind (`grow` vs `fixed-height`).
- New `placement` state in `workspaceStore` (`panelId → {column, order, size}`) persisted to `rtb.workspace.v1` (bump to v2 with defensive migration from v1 order-only).
- Render every column data-driven from the registry filtered by placement; wrap each panel in `PanelShell`.
- dnd-kit multi-container docking: drag between columns + reorder within, resize per panel.
- Preserve ALL trading-critical behaviors: deep-link anchors + hash-scroll, focus mode + hotkeys 1-5/f/Space/?/Esc, per-panel `ErrorBoundary`, responsive `colVisible`/`COLUMN_TRACKS`, staggered reveal, es-AR format, per-TF colors, dark theme.
- "Reset layout" restores registry defaults; Vitest coverage for placement/migration/cross-column move.

### Out of Scope
- Free-floating absolute grid (react-grid-layout); pop-out/multi-monitor windows.
- Removing/consolidating any indicator table (the moat — never touched).
- Removing horizontal scroll / new responsive breakpoints (Fase 2.2).
- Any `backend/` or `backend_nautilus/` change.

## Capabilities

### New Capabilities
- None.

### Modified Capabilities
- `dockable-layout`: extend from Column-5-only reorder+resize to **cross-column** docking across all columns 1–5, with a placement model and per-panel-type sizing.

## Approach

**Option A (recommended): dnd-kit multiple-containers.** Keeps the 5-column trading shell traders expect, reuses Stage 1 (`PanelShell`, `workspaceStore`, `workspaceMode`, dnd-kit) heavily, and fits the existing responsive/focus/deep-link machinery. Each column becomes a droppable rendered from registry+placement; panels are sortable items that can cross column boundaries. **Option B (react-grid-layout)** rejected: bigger rewrite, loses the column model, higher risk to the fixed path — leave final call to design.

**Heterogeneous sizing:** panels 1–4 mix `flex:1 grow` (AggressiveOrders, DomTable, FootprintLiveTable, SignalsHistoryPanel) and `fixed-height` (WhalePercentiles, OBDepthTable, VolumeAnalysisTable). Registry tags each panel's sizing kind; dockable resize applies only to the kind that supports it, `fixed` mode keeps today's exact flex values.

**Size honesty:** large change. Suggest task slicing — (1) registry-for-all-columns, (2) placement store + v1→v2 migration, (3) cross-column dnd render, (4) per-panel-type resize semantics, (5) migrate each column, preserve behaviors. Design SHOULD forecast chained PRs (>400-line budget risk: High).

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `frontend/src/config/panelRegistry.ts` | Modified | Describe all col1–5 panels: defaultColumn, order, sizing kind |
| `frontend/src/stores/workspaceStore.ts` | Modified | Placement model (`column`+order+size); v1→v2 migration |
| `frontend/src/pages/TradingPage.tsx` | Modified | Data-driven columns; multi-container dnd; fixed path unchanged |
| `frontend/src/components/layout/PanelShell.tsx` | Modified | Support cross-column drag + per-type resize |
| `frontend/src/**/*.test.tsx` | New | Placement, migration, cross-column move, behavior-preservation |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| Data-driven refactor regresses fixed layout | High | `fixed` renders untouched today's JSX; snapshot/visual test both modes |
| Deep-link / focus / hotkeys break under new render | High | Preserve `data-col`, `id="panel-*"`, `PANEL_TO_COLUMN`; explicit tests |
| Cross-column dnd + heterogeneous sizing complexity | High | Registry sizing kind; slice into chained PRs; resize only where valid |
| Scope creep beyond column model | Med | Hard rejection of react-grid-layout; column shell stays |
| Corrupt v2 placement breaks render | Med | Defensive merge + Reset (mirror Stage 1 load()) |

## Rollback Plan

Additive and reversible: `workspaceMode` default stays `fixed` → `TradingPage` renders today's exact grid. Disabling/removing the flag, reverting registry/store to Stage 1 shape, and dropping new tests restores Stage 1. `rtb.workspace.v1→v2` is an isolated key; corrupt/reset there can never affect `colVisible` or table-visibility. No backend, no migration of trading data.

## LEGACY vs CANÓNICO / Fidelity

**CANÓNICO frontend only.** No `backend/` (LEGACY) or `backend_nautilus/` change. Zero impact on backtest determinism, parity, or wall-clock fidelity — pure presentation-layer UI state.

## Success Criteria

- [ ] `workspaceMode` defaults to `fixed`; layout byte-for-byte unchanged when off.
- [ ] In `dockable` mode, ANY panel moves across columns, reorders, resizes; persists across reload.
- [ ] Deep-links/hash-scroll, focus mode + hotkeys, per-panel ErrorBoundary, `colVisible` presets all still work.
- [ ] Reset restores defaults; corrupt/v1 storage migrates or degrades gracefully.
- [ ] No indicator table removed; no backend touched.
- [ ] `cd frontend && npm test` green.
